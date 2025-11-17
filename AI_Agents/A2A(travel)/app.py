import streamlit as st
import requests
import datetime
import uuid

# -----------------------------------------------------------
# CONFIG
# -----------------------------------------------------------

ASSISTANT_URL = "http://localhost:8001/a2a/invoke"
TRAVEL_URL = "http://localhost:8002/a2a/invoke"
FLIGHT_URL = "http://localhost:8003/a2a/invoke"
HOTEL_URL = "http://localhost:8004/a2a/invoke"

AGENTS = {
    "Assistant": ASSISTANT_URL,
    "Travel Planner": TRAVEL_URL,
    "Flight Agent": FLIGHT_URL,
    "Hotel Agent": HOTEL_URL
}

st.set_page_config(page_title="A2A Travel Planner", page_icon="🧭", layout="wide")

# -----------------------------------------------------------
# SESSION STATE
# -----------------------------------------------------------
if "messages" not in st.session_state:
    st.session_state.messages = []

if "message_id" not in st.session_state:
    st.session_state.message_id = 0


# -----------------------------------------------------------
# UI HEADER
# -----------------------------------------------------------
st.title("🧭 Multi-Agent Travel Planner (A2A)")
st.caption("Assistant → Travel → Flight + Hotel (LLM-routed)")

st.write("---")

# -----------------------------------------------------------
# SIDEBAR
# -----------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Controls")

    if st.button("🗑 Clear Chat"):
        st.session_state.messages = []
        st.rerun()

    st.subheader("Agent Endpoints")
    st.json(AGENTS)


# -----------------------------------------------------------
# HELPERS
# -----------------------------------------------------------

def send_to_assistant(user_text: str):
    """Send message to Assistant Agent."""
    try:
        resp = requests.post(
            ASSISTANT_URL,
            json={"message": user_text},
            timeout=25
        )
        return resp.json()
    except Exception as e:
        return {"error": str(e)}


def render_event_block(event, indent=0):
    """Nicely display A2A event structure."""
    pad = " " * indent

    if isinstance(event, str):
        st.markdown(f"{pad}- `{event}`")
        return

    # event is dict
    with st.container():
        role = event.get("role", "")
        kind = event.get("kind", "")
        msg_id = event.get("messageId", "")
        context = event.get("contextId", "")
        state = event.get("state", "")

        if kind == "message":
            st.markdown(f"{pad}📩 **{role}** (messageId: `{msg_id}`)")
            for part in event.get("parts", []):
                text = part.get("text", "")
                st.markdown(f"{pad}▶️ {text}")

        elif kind in ["task-status-update", "TaskStatusUpdateEvent"]:
            st.markdown(
                f"{pad}🟦 Task Status: **{state}** (context: `{context}`)"
            )
            msg = event.get("status", {}).get("message", {})
            if msg:
                parts = msg.get("parts", [])
                for p in parts:
                    st.markdown(f"{pad}📝 {p.get('text')}")

        else:
            st.markdown(f"{pad}- `{event}`")


def append_to_history(sender, content, raw_events):
    st.session_state.messages.append({
        "id": str(uuid.uuid4()),
        "sender": sender,
        "text": content,
        "events": raw_events,
        "timestamp": datetime.datetime.now().strftime("%H:%M:%S")
    })


# -----------------------------------------------------------
# CHAT WINDOW
# -----------------------------------------------------------

st.subheader("💬 Conversation")

for msg in st.session_state.messages:
    with st.chat_message(msg["sender"]):
        st.markdown(f"**{msg['sender']}** · *{msg['timestamp']}*")
        st.write(msg["text"])

        # show events
        if msg["events"]:
            with st.expander("📦 Raw Agent Events"):
                for ev in msg["events"]:
                    render_event_block(ev, indent=2)

st.write("---")

# -----------------------------------------------------------
# USER INPUT
# -----------------------------------------------------------

user_input = st.chat_input("Type your travel request...")

if user_input:
    # Add user message to chat
    append_to_history("user", user_input, raw_events=None)

    # Call Assistant
    assistant_response_json = send_to_assistant(user_input)

    # Extract assistant summary text
    assistant_text = "I couldn't parse the response."

    # Try extracting text from events
    events = assistant_response_json.get("events", [])

    for ev in events:
        if isinstance(ev, dict) and ev.get("kind") == "message":
            parts = ev.get("parts", [])
            if parts:
                assistant_text = parts[0].get("text", assistant_text)

    append_to_history("assistant", assistant_text, events)

    st.rerun()
st.subheader("📡 Agent Communication Log")

cols = st.columns(4)
agents_list = ["assistant", "travel", "flight", "hotel"]
urls = [ASSISTANT_URL, TRAVEL_URL, FLIGHT_URL, HOTEL_URL]




log_endpoints = {
    "assistant": "http://localhost:8001/logs",
    "travel": "http://localhost:8002/logs",
    "flight": "http://localhost:8003/logs",
    "hotel": "http://localhost:8004/logs"
    }

all_logs = []

for agent, endpoint in log_endpoints.items():
    try:
        logs = requests.get(endpoint, timeout=2).json()
        for item in logs:
            item["agent"] = agent
            all_logs.append(item)
    except Exception as e:
        st.error(f"Failed to fetch logs from {agent}: {e}")

# Sort logs by timestamp
all_logs = sorted(all_logs, key=lambda x: x["timestamp"])

for log in all_logs:
    st.markdown(
        f"**[{log['timestamp']}]** `{log['from']}` → `{log['to']}`: {log['message']}"
    )

