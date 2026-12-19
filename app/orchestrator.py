"""Supervisor: guardrails -> triage -> specialist agent -> reply, with a trace of every step."""
import logging
import uuid

from . import agents, db, guardrails
from .config import settings
from .tools import ToolContext

log = logging.getLogger("claims")


def build_prompt(policy: dict, thread_id: str, message: str) -> str:
    # The Converse API is stateless, so recent history is sent with every call
    history = db.recent_messages(thread_id, settings.history_turns)
    lines = [f"{m['role']}: {m['content']}" for m in history]
    return (
        f"Customer: {policy['holder']}, {policy['type']} policy {policy['policy_number']} "
        f"(sum insured ₹{policy['sum_insured_inr']:,}).\n"
        f"Recent conversation:\n{chr(10).join(lines) if lines else '(none)'}\n\n"
        f"Current message: {message}"
    )


def handle_message(runtime, policy_number: str, message: str, thread_id: str | None = None) -> dict:
    thread_id = thread_id or uuid.uuid4().hex
    policy = db.get_policy(policy_number)
    if policy is None:
        return {"thread_id": thread_id, "reply": "Unknown policy number.", "route": None, "blocked": True}

    allowed, reason = guardrails.check_input(message)
    if not allowed:
        db.log_event(thread_id, "guardrail_blocked", {"reason": reason})
        return {"thread_id": thread_id, "reply": guardrails.BLOCKED_REPLY, "route": None, "blocked": True}

    ctx = ToolContext(thread_id=thread_id, policy_number=policy_number)
    prompt = build_prompt(policy, thread_id, message)
    db.add_message(thread_id, "user", message)

    try:
        route = runtime.route(prompt, ctx, message)
        agent_name = agents.ROUTES[route]
        db.log_event(thread_id, "triage", {"route": route, "agent": agent_name})
        reply = runtime.run(agent_name, prompt, ctx).strip() or "Sorry, I have no answer for that."
        db.log_event(thread_id, "agent_reply", {"agent": agent_name, "chars": len(reply)})
    except Exception as exc:  # keep the chat alive and record what failed
        log.exception("agent run failed")
        db.log_event(thread_id, "error", {"error": str(exc)[:300]})
        route, reply = None, "Something went wrong while contacting the medical claims agents. Please try again."

    db.add_message(thread_id, "assistant", reply)
    return {"thread_id": thread_id, "reply": reply, "route": route, "blocked": False}


def decide_claim(claim_id: str, approved: bool, reviewer: str) -> dict | None:
    """Adjuster decision (human in the loop). Posts the outcome back into the customer's chat."""
    before = db.get_claim(claim_id)
    if before is None:
        return None
    after = db.decide_claim(claim_id, approved, reviewer)
    if before["status"] == "pending_review" and after["thread_id"]:
        verb = "approved" if approved else "rejected"
        db.add_message(after["thread_id"], "assistant",
                       f"Update: your claim {claim_id} for ₹{after['amount_inr']:,} was {verb} by {reviewer}.")
        db.log_event(after["thread_id"], "adjuster_decision",
                     {"id": claim_id, "status": after["status"], "reviewer": reviewer})
    return after
