import os
import uuid
import asyncio
import requests
import uvicorn

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.requests import Request
import datetime


from a2a.types import (
    AgentCard,
    AgentSkill,
    AgentCapabilities,
    Message,
    MessageSendParams,
)

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue

from llm import call_llm   # your Gemini wrapper

REGISTRY_URL = os.getenv("REGISTRY_URL", "http://localhost:9000")
PORT = int(os.getenv("FLIGHT_PORT", 8003))

AGENT_LOGS = []

def log_event(source, target, message):
    AGENT_LOGS.append({
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
        "from": source,
        "to": target,
        "message": message
    })

# -------------------------------------------------------------------
# ✈️ Flight Executor
# -------------------------------------------------------------------
class FlightExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, queue: EventQueue):
        # raw user text extracted by our dispatcher
        text = getattr(context, "raw_text", "")

        # Let LLM infer what flights to suggest (mock)
        prompt = f"""
You are a Flight Booking Agent.

User message:
{text}

Produce a list of 3 flight options (mock data):
- Airline name
- Departure time
- Price (INR)
- Short note

Return plain text, not JSON.
"""

        response = call_llm(prompt)

        message = Message(
            messageId=str(uuid.uuid4()),
            role="agent",
            parts=[
                {
                    "kind": "text",
                    "text": f"Flight Agent Results:\n\n{response}"
                }
            ],
        )

        await queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, queue: EventQueue):
        cancel_msg = Message(
            messageId=str(uuid.uuid4()),
            role="agent",
            parts=[{"kind": "text", "text": "Flight request cancelled."}],
        )
        await queue.enqueue_event(cancel_msg)


# -------------------------------------------------------------------
# ✈️ Build App
# -------------------------------------------------------------------
def create_app():
    app = Starlette()

    skill = AgentSkill(
        id="flight",
        name="Flight Booking",
        description="Provides mock flight options",
        tags=["flight", "travel"],
    )

    card = AgentCard(
        name="Flight Agent",
        description="Suggests mock flight options for a trip",
        version="1.0.0",
        url=f"http://localhost:{PORT}/",
        protocolVersion="0.3.0",
        preferredTransport="JSONRPC",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[skill],
    )

    # ------------- WELL-KNOWN CARD ----------------
    @app.route("/.well-known/agent.json")
    async def agent_json(request: Request):
        return JSONResponse(card.model_dump())

    @app.route("/health")
    async def health(request: Request):
        return JSONResponse({"status": "healthy", "agent": card.name})

    @app.route("/logs", methods=["GET"])
    async def get_logs(request: Request):
        return JSONResponse(AGENT_LOGS)

    # -------------------------------------------------------------------
    # ✈️ A2A-style /a2a/invoke (manual dispatcher, correct for your SDK)
    # -------------------------------------------------------------------
    @app.route("/a2a/invoke", methods=["POST"])
    async def local_invoke(request: Request):
        body = await request.json()
        msg = body.get("message", body)

        # Allow plain text
        if isinstance(msg, str):
            msg = {"role": "user", "parts": [{"kind": "text", "text": msg}]}

        # Normalize parts to simple text
        parts = [
            {"kind": p.get("kind", "text"), "text": p.get("text", "")}
            for p in msg.get("parts", [])
        ]

        # Build A2A Message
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

        # Extract raw text for executor
        raw_text = " ".join(p["text"] for p in parts if p.get("text"))
        setattr(ctx, "raw_text", raw_text)

        # Run executor
        queue = EventQueue()
        executor = FlightExecutor()
        await executor.execute(ctx, queue)

        # Drain queue (correct for your EventQueue)
        results = []
        while True:
            try:
                ev = await queue.dequeue_event(no_wait=True)
            except asyncio.QueueEmpty:
                break
            except Exception:
                break

            # Convert event to serializable structure
            if hasattr(ev, "model_dump"):
                results.append(ev.model_dump())
            elif hasattr(ev, "__dict__"):
                results.append(ev.__dict__)
            else:
                results.append(str(ev))

            queue.task_done()

        return JSONResponse({"events": results})

    # -------------------------------------------------------------------
    # ✈️ Register at registry
    # -------------------------------------------------------------------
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


# -------------------------------------------------------------------
# ✈️ MAIN
# -------------------------------------------------------------------
if __name__ == "__main__":
    print(f"✈️  Flight Agent running on port {PORT}")
    log_event("system", "startup", "Agent starting...")

    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="info")
