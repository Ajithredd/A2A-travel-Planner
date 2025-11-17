import os
import uuid
import asyncio
import requests
import uvicorn

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.requests import Request

from a2a.types import AgentCard, AgentSkill, AgentCapabilities, Message, MessageSendParams
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
import datetime


REGISTRY_URL = os.getenv("REGISTRY_URL", "http://localhost:9000")
PORT = int(os.getenv("HOTEL_PORT", 8004))

AGENT_LOGS = []

def log_event(source, target, message):
    AGENT_LOGS.append({
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
        "from": source,
        "to": target,
        "message": message
    })

class HotelExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, queue: EventQueue):
        # Get raw text stored by /a2a/invoke
        text = getattr(context, "raw_text", "")

        # Very simple "mock" hotel options – you can later make this smarter
        hotels = [
            {"name": "Goa Beach Resort", "price": 3500, "rating": 4.3},
            {"name": "Sunset Bay Hotel", "price": 4200, "rating": 4.5},
            {"name": "Palm Grove Stay", "price": 2800, "rating": 4.0},
        ]

        msg_text = (
            f"Hotel Agent: Here are some hotel options for your query:\n"
            f"User request: {text}\n\n"
            + "\n".join(
                f"- {h['name']} — ₹{h['price']}/night, rating {h['rating']}"
                for h in hotels
            )
        )

        message = Message(
            messageId=str(uuid.uuid4()),
            role="agent",
            parts=[{"kind": "text", "text": msg_text}],
        )

        await queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, queue: EventQueue):
        cancel_msg = Message(
            messageId=str(uuid.uuid4()),
            role="agent",
            parts=[{"kind": "text", "text": "Hotel request cancelled."}],
        )
        await queue.enqueue_event(cancel_msg)


def create_app():
    app = Starlette()

    skill = AgentSkill(
        id="hotel",
        name="Hotel Booking",
        description="Provides mock hotel options for a trip.",
        tags=["hotel", "travel"],
    )

    card = AgentCard(
        name="Hotel Agent",
        description="Books / suggests hotels (mock data).",
        version="1.0.0",
        url=f"http://localhost:{PORT}/",
        protocolVersion="0.3.0",
        preferredTransport="JSONRPC",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[skill],
    )

    # --- Well-known metadata route ---
    @app.route("/.well-known/agent.json")
    async def agent_json(request: Request):
        return JSONResponse(card.model_dump())

    @app.route("/health")
    async def health(request: Request):
        return JSONResponse({"status": "healthy", "agent": card.name})

    @app.route("/logs", methods=["GET"])
    async def get_logs(request: Request):
        return JSONResponse(AGENT_LOGS)

    # --- A2A-style invoke route (manual dispatcher) ---
    @app.route("/a2a/invoke", methods=["POST"])
    async def local_invoke(request: Request):
        body = await request.json()
        msg = body.get("message", body)

        # Allow simple string message
        if isinstance(msg, str):
            msg = {"role": "user", "parts": [{"kind": "text", "text": msg}]}

        parts = [
            {"kind": p.get("kind", "text"), "text": p.get("text", "")}
            for p in msg.get("parts", [])
        ]

        # Build Message expected by SDK (needs messageId)
        message = Message(
            messageId=str(uuid.uuid4()),
            role=msg.get("role", "user"),
            parts=parts,
        )

        send_params = MessageSendParams(message=message)

        ctx = RequestContext(
            request=send_params,
            task_id=str(uuid.uuid4()),
            context_id="ctx-" + str(uuid.uuid4())[:8],
        )

        # Store raw text for executor convenience
        raw_text = " ".join(p["text"] for p in parts if p.get("text"))
        setattr(ctx, "raw_text", raw_text)

        queue = EventQueue()
        executor = HotelExecutor()
        await executor.execute(ctx, queue)

        results = []
        while True:
            try:
                ev = await queue.dequeue_event(no_wait=True)
            except asyncio.QueueEmpty:
                break
            except Exception:
                break

            if hasattr(ev, "model_dump"):
                results.append(ev.model_dump())
            elif hasattr(ev, "__dict__"):
                results.append(ev.__dict__)
            else:
                results.append(str(ev))

            queue.task_done()

        return JSONResponse({"events": results})

    # --- Register with registry ---
    try:
        resp = requests.post(
            f"{REGISTRY_URL}/register",
            json={
                "id": card.name.lower().replace(" ", "_"),
                "name": card.name,
                "url": card.url,
                "agent_card": card.model_dump(),
            },
            timeout=3,
        )
        if resp.status_code == 200:
            print(f"✅ {card.name} registered with Registry")
        else:
            print(f"⚠️ Registry error for {card.name}: {resp.text}")
    except Exception as e:
        print(f"❌ Could not register {card.name}: {e}")

    return app


if __name__ == "__main__":
    print(f"🏨 Hotel Agent on port {PORT}")
    log_event("system", "startup", "Agent starting...")

    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="info")
