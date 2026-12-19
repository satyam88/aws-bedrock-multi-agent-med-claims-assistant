"""FastAPI app: chat API, medical-claims adjuster review API, trace API and a small web UI."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, orchestrator
from .config import settings
from .runtime import build_runtime

logging.basicConfig(level=logging.INFO)
APP_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    app.state.runtime = build_runtime()
    logging.getLogger("claims").info("Agent runtime: %s", settings.agent_runtime)
    yield


app = FastAPI(title="SecureLife Medical Claims Agents (Amazon Bedrock)", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


class ChatIn(BaseModel):
    policy_number: str = Field(min_length=1, max_length=20)
    message: str = Field(min_length=1, max_length=settings.max_message_chars)
    thread_id: str | None = Field(default=None, max_length=64)


class DecisionIn(BaseModel):
    approved: bool
    reviewer: str = Field(min_length=1, max_length=60)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (APP_DIR / "templates" / "index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "runtime": settings.agent_runtime}


@app.get("/api/policies")
def policies() -> list[dict]:
    return db.list_policies()


@app.post("/api/chat")
def chat(body: ChatIn, request: Request) -> dict:
    return orchestrator.handle_message(request.app.state.runtime, body.policy_number,
                                       body.message, body.thread_id)


@app.get("/api/history/{thread_id}")
def history(thread_id: str) -> list[dict]:
    return db.recent_messages(thread_id, 100)


@app.get("/api/events/{thread_id}")
def events(thread_id: str) -> list[dict]:
    return db.list_events(thread_id)


@app.get("/api/claims/{policy_number}")
def claims(policy_number: str) -> list[dict]:
    return db.list_claims(policy_number=policy_number)


# Adjuster view. In production protect these with Amazon Cognito (or your IdP) and an adjuster role.
@app.get("/api/reviews")
def reviews() -> list[dict]:
    return db.list_claims(status="pending_review")


@app.post("/api/reviews/{claim_id}")
def decide(claim_id: str, body: DecisionIn) -> dict:
    result = orchestrator.decide_claim(claim_id, body.approved, body.reviewer)
    if result is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    return result
