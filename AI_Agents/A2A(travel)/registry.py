from fastapi import FastAPI
from pydantic import BaseModel
import uvicorn

app = FastAPI(title="A2A Registry")
REGISTRY = {}

class Registration(BaseModel):
    id: str
    name: str
    url: str
    agent_card: dict

@app.post("/register")
def register_agent(agent: Registration):
    REGISTRY[agent.id] = agent.dict()
    print(f"✅ Registered: {agent.name}")
    return {"registered": agent.id, "count": len(REGISTRY)}

@app.get("/agents")
def list_agents():
    return {"agents": list(REGISTRY.values())}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=9000)
