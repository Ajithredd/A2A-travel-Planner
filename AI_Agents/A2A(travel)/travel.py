import os
import uuid
import json
import requests
import uvicorn

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.events.in_memory_queue_manager import InMemoryQueueManager
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.apps import A2AStarletteApplication

from a2a.types import (
    AgentCard,
    AgentCapabilities,
    AgentSkill,
    Message,
    MessageSendConfiguration,
    TaskStatus,
    TaskState,
    TaskStatusUpdateEvent,
)

from a2a.client.client import Client
from a2a.client.card_resolver import A2ACardResolver

from a2a.utils import new_agent_text_message
from llm import call_llm


REGISTRY_URL = os.getenv("REGISTRY_URL", "http://localhost:9000")
PORT = int(os.getenv("TRAVEL_PORT", 8002))


# ----------------- HELPERS ----------------- #

def discover_agents():
    """Fetch list of agents from registry."""
    try:
        resp = requests.get(f"{REGISTRY_URL}/agents", timeout=3)
        return resp.json()
    except Exception:
        return {}


async def call_remote_agent(agent_url: str, user_text: str):
    """
    Call another agent (flight / hotel) via A2AClient + A2ACardResolver.

    NOTE: your A2A server exposes POST /, so agent_url must end with "/".
    """
    if not agent_url.endswith("/"):
        agent_url = agent_url + "/"

    resolver = A2ACardResolver(
        cards={
            "remote": {
                "url": agent_url
            }
        }
    )

    client = Client(card_resolver=resolver)

    msg = Message(
        message_id=str(uuid.uuid4()),
        role="user",
        parts=[{"kind": "text", "text": user_text}],
    )

    response = await client.send_message(
        "remote",
        msg,
        configuration=MessageSendConfiguration(
            blocking=True,
            history_length=20,
        ),
    )

    return response.result.task


def render_task_history(task) -> str:
    """Flatten Task.history into 'role: text' lines."""
    if not task or not getattr(task, "history", None):
        return ""

    lines = []
    for event in task.history:
        if not event.message or not event.message.parts:
            continue
        part = event.message.parts[0]
        try:
            text = part.root.text
        except Exception:
            text = ""
        if text:
            lines.append(f"{event.message.role}: {text}")

    return "\n".join(lines)


# ----------------- EXECUTOR ----------------- #

class TravelExecutor(AgentExecutor):
    """
    Travel Planner:
    - Understands the full conversation context.
    - Checks if it has enough info (destination, dates, travellers, etc.).
    - If not → signals input_required with a question.
    - If yes → calls Flight + Hotel agents and summarizes their results.
    """

    async def execute(self, context: RequestContext, queue: EventQueue) -> None:
        user_text = context.get_user_input() or ""
        task = context.current_task
        history_text = render_task_history(task)

        # ---- 1) Ask LLM: do we have enough info? ----
        planner_prompt = f"""
You are a travel planner agent.

Full conversation:
{history_text}

Latest user message:
{user_text}

Decide if you have enough information to plan a trip:
- destination city/region
- start date
- end date
- number of travelers

Return STRICT JSON:
{{
  "ready_to_book": true | false,
  "missing_question": "string (if ready_to_book=false)",
  "normalized_request": "one-line summary including destination, dates, and travelers if known"
}}
"""
        planner_raw = call_llm(planner_prompt)

        try:
            planner = json.loads(planner_raw)
        except Exception:
            planner = {
                "ready_to_book": False,
                "missing_question": "Please confirm your destination and travel dates.",
                "normalized_request": user_text,
            }

        ready = planner.get("ready_to_book", False)
        missing_q = planner.get("missing_question", "")
        normalized = planner.get("normalized_request", user_text)

        # ---- 2) If more info needed, signal input_required ----
        if not ready:
            question = missing_q or "Could you share your destination and travel dates?"

            msg = new_agent_text_message(
                f"Travel Planner needs more information from the user:\n\n{question}"
            )

            event = TaskStatusUpdateEvent(
                task_id=context.task_id,
                context_id=context.context_id,
                status=TaskStatus(
                    state=TaskState.input_required,
                    message=msg,
                ),
                final=False,
            )

            await queue.enqueue_event(event)
            return

        # ---- 3) We have enough info → call Flight + Hotel agents ----
        agents = discover_agents()

        flight_url = None
        hotel_url = None

        for agent_id, data in agents.items():
            name = agent_id.lower()
            if "flight" in name:
                flight_url = data["url"]
            if "hotel" in name:
                hotel_url = data["url"]

        flight_history = ""
        hotel_history = ""

        if flight_url:
            flight_task = await call_remote_agent(
                flight_url,
                f"Plan flight options for this trip: {normalized}",
            )
            flight_history = render_task_history(flight_task)

        if hotel_url:
            hotel_task = await call_remote_agent(
                hotel_url,
                f"Plan hotel options for this trip: {normalized}",
            )
            hotel_history = render_task_history(hotel_task)

        # ---- 4) Summarize everything back to user (through assistant) ----
        summary_prompt = f"""
You are the travel planner agent.

User request (normalized):
{normalized}

Flight agent history:
{flight_history}

Hotel agent history:
{hotel_history}

Write a clear, friendly trip summary including:
- Suggested flights
- Suggested hotels
- Any assumptions you made
- Next steps for the user to confirm

Return plain text only.
"""
        summary_text = call_llm(summary_prompt)

        final_msg = new_agent_text_message(
            f"Travel plan for {normalized}:\n\n{summary_text}"
        )

        event = TaskStatusUpdateEvent(
            task_id=context.task_id,
            context_id=context.context_id,
            status=TaskStatus(
                state=TaskState.completed,
                message=final_msg,
            ),
            final=True,
        )

        await queue.enqueue_event(event)

    async def cancel(self, context: RequestContext, queue: EventQueue) -> None:
        msg = new_agent_text_message("Travel task cancelled.")
        event = TaskStatusUpdateEvent(
            task_id=context.task_id,
            context_id=context.context_id,
            status=TaskStatus(
                state=TaskState.canceled,
                message=msg,
            ),
            final=True,
        )
        await queue.enqueue_event(event)


# ----------------- APP / SERVER ----------------- #

def create_app():
    skill = AgentSkill(
        id="travel_planner",
        name="Travel Planner",
        description="Understands trip requests and orchestrates flight & hotel agents.",
        tags=["travel", "planner", "orchestrator"],
    )

    card = AgentCard(
        name="Travel Planner Agent",
        description="Middle agent that understands trip context and calls Flight & Hotel agents.",
        version="1.0.0",
        url=f"http://localhost:{PORT}/",   # important: ends with "/"
        # DO NOT use 0.3.0 here; that would cause /a2a/invoke
        protocol_version="0.2.0",
        preferred_transport="JSONRPC",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(
            streaming=True,
        ),
        skills=[skill],
    )

    handler = DefaultRequestHandler(
        agent_executor=TravelExecutor(),
        task_store=InMemoryTaskStore(),
        queue_manager=InMemoryQueueManager(),
    )

    server = A2AStarletteApplication(
        agent_card=card,
        http_handler=handler,
    )

    app = server.build()
    return app


if __name__ == "__main__":
    print(f"🧳 Travel Planner Agent running on port {PORT}")
    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="info")
