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
PORT = int(os.getenv("ASSISTANT_PORT", 8001))


# ----------------- HELPERS ----------------- #

def discover_agents():
    """Fetch agent registry info from REGISTRY_URL."""
    try:
        resp = requests.get(f"{REGISTRY_URL}/agents", timeout=3)
        return resp.json()
    except Exception:
        return {}


async def call_agent(agent_url: str, message: Message):
    """
    Call another A2A agent using A2AClient + A2ACardResolver.
    NOTE: Our server exposes POST /, so url must end with "/".
    """
    resolver = A2ACardResolver(
        cards={
            "remote": {
                "url": agent_url  # e.g., "http://localhost:8002/"
            }
        }
    )

    client = Client(card_resolver=resolver)

    response = await client.send_message(
        "remote",
        message,
        configuration=MessageSendConfiguration(
            blocking=True,
            history_length=20,
        ),
    )

    return response.result.task  # Task object from remote agent


def render_history_text(task) -> str:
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

class AssistantExecutor(AgentExecutor):

    async def execute(self, context: RequestContext, queue: EventQueue) -> None:
        """
        Main orchestrator:
        - talks to user
        - routes to travel / flight / hotel via A2A
        """
        user_message = context.get_user_input() or ""
        task = context.current_task
        history_text = render_history_text(task)

        router_prompt = f"""
You are a routing assistant.

Conversation so far:
{history_text}

User message:
{user_message}

Decide:
- "assistant"  → answer directly
- "travel"     → send to travel planner agent
- "flight"     → send to flight agent
- "hotel"      → send to hotel agent

If information is missing, ask a follow-up question.

Return STRICT JSON:
{{
  "action": "assistant" | "travel" | "flight" | "hotel",
  "assistant_reply": "string",
  "needs_more_info": true | false,
  "missing_field_question": "string"
}}
"""
        router_raw = call_llm(router_prompt)

        try:
            router = json.loads(router_raw)
        except Exception:
            router = {
                "action": "assistant",
                "assistant_reply": "Sorry, I could not route this properly.",
                "needs_more_info": False,
                "missing_field_question": "",
            }

        action = router.get("action", "assistant")
        needs_more = router.get("needs_more_info", False)
        missing_q = router.get("missing_field_question", "")
        assistant_reply = router.get("assistant_reply", "")

        # --- Case 1: need more info from user ---
        if needs_more:
            reply = missing_q or "Could you clarify your request?"
            await self._respond(queue, context, reply)
            return

        # --- Case 2: handle locally as assistant ---
        if action == "assistant":
            reply = assistant_reply or f"You said: {user_message}"
            await self._respond(queue, context, reply)
            return

        # --- Case 3: route to another agent (travel / flight / hotel) ---
        agents = discover_agents()
        target_url = None

        for agent_id, data in agents.items():
            # Example: "travel" in "travel_planner_agent"
            if action in agent_id.lower():
                target_url = data["url"]
                break

        if not target_url:
            await self._respond(queue, context, f"I couldn't find a '{action}' agent.")
            return

        # Ensure URL ends with "/" because your server exposes POST /
        if not target_url.endswith("/"):
            target_url = target_url + "/"

        forward_message = Message(
            message_id=str(uuid.uuid4()),
            role="user",
            parts=[{"kind": "text", "text": user_message}],
        )

        remote_task = await call_agent(target_url, forward_message)
        remote_history = render_history_text(remote_task)

        summary_prompt = f"""
You are the main assistant summarizing a sub-agent's response.

User message:
{user_message}

Sub-agent type: {action}

Sub-agent conversation:
{remote_history}

Give a short, clear answer to the user summarizing the result.
"""
        summary_text = call_llm(summary_prompt)

        await self._respond(queue, context, summary_text)

    async def cancel(self, context: RequestContext, queue: EventQueue) -> None:
        await self._respond(queue, context, "Task cancelled.")

    async def _respond(self, queue: EventQueue, context: RequestContext, text: str) -> None:
        msg = new_agent_text_message(text)

        event = TaskStatusUpdateEvent(
            task_id=context.task_id,
            context_id=context.context_id,
            status=TaskStatus(
                state=TaskState.completed,
                message=msg,
            ),
            final=True,
        )

        await queue.enqueue_event(event)


# ----------------- APP / SERVER ----------------- #

def create_app():
    skill = AgentSkill(
        id="assistant",
        name="Assistant",
        description="User-facing orchestrator that routes to travel/flight/hotel agents.",
        tags=["assistant", "router"],
    )

    card = AgentCard(
        name="Assistant Agent",
        description="Front-facing orchestrator agent.",
        version="1.0.0",
        url=f"http://localhost:{PORT}/",   # important: ends with "/"
        # IMPORTANT: do NOT use 0.3.0 here, that would try /a2a/invoke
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
        agent_executor=AssistantExecutor(),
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
    print(f"🤖 Assistant Agent running on port {PORT}")
    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="info")
