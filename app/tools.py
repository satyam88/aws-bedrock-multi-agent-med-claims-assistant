"""Tools the medical-claims agents can call through Converse tool use.

Security rule: the policy number and thread ID come from the signed-in session (ToolContext),
never from the model, so an agent can only read or file claims for the current customer.
"""
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import db
from .config import settings

CLAIM_TYPES = ["hospitalisation", "day_care", "pre_post_hospitalisation", "ambulance"]
AMBULANCE_LIMIT_INR = 3000


@dataclass
class ToolContext:
    thread_id: str
    policy_number: str


# Converse API toolSpec entries
TOOL_SPECS = {
    "get_my_policy": {
        "description": "Get the current customer's health policy: plan, sum insured, deductible, co-payment, status and validity.",
        "inputSchema": {"json": {"type": "object", "properties": {}, "required": []}},
    },
    "search_policy_docs": {
        "description": "Search the official health coverage rules: what is covered, exclusions, waiting periods, documents and the claims process.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to look up"}},
            "required": ["query"],
        }},
    },
    "get_claim_status": {
        "description": "Get the status of one claim by its ID, for example CLM-7001.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"claim_id": {"type": "string"}},
            "required": ["claim_id"],
        }},
    },
    "list_my_claims": {
        "description": "List all medical claims on the current customer's policy.",
        "inputSchema": {"json": {"type": "object", "properties": {}, "required": []}},
    },
    "file_claim": {
        "description": "File a new medical claim on the current customer's health policy. Claims above the "
                       "auto-approval limit go to a human medical claims adjuster.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "claim_type": {"type": "string", "enum": CLAIM_TYPES},
                "hospital_name": {"type": "string", "description": "Hospital or clinic name and city"},
                "amount_inr": {"type": "integer", "description": "Claimed amount in rupees"},
                "incident_date": {"type": "string", "description": "Admission or treatment date, YYYY-MM-DD"},
                "description": {"type": "string", "description": "Illness or treatment, in one or two sentences"},
            },
            "required": ["claim_type", "hospital_name", "amount_inr", "incident_date", "description"],
        }},
    },
}


def _clean(value, max_len: int = 300) -> str:
    """Model output is untrusted: force to a short plain string."""
    return str(value or "").strip()[:max_len]


def get_my_policy(ctx: ToolContext) -> dict:
    return db.get_policy(ctx.policy_number) or {"error": "Policy not found."}


def search_policy_docs(ctx: ToolContext, query: str) -> dict:
    query = _clean(query, 300)
    if settings.kb_id:
        return {"source": "bedrock_knowledge_base", "results": kb_search(query)}
    return {"source": "local_docs", "results": local_doc_search(query)}


def get_claim_status(ctx: ToolContext, claim_id: str) -> dict:
    claim = db.get_claim(_clean(claim_id, 20).upper())
    if not claim or claim["policy_number"] != ctx.policy_number:
        return {"error": f"Claim {claim_id} not found on this policy."}
    return claim


def list_my_claims(ctx: ToolContext) -> dict:
    return {"claims": db.list_claims(policy_number=ctx.policy_number)}


def estimate_payout(policy: dict, amount: int) -> int:
    """Amount minus the deductible, then minus the co-payment share (senior plans)."""
    after_deductible = max(amount - policy["deductible_inr"], 0)
    return round(after_deductible * (100 - policy["copay_percent"]) / 100)


def file_claim(ctx: ToolContext, claim_type: str, hospital_name: str, amount_inr, incident_date: str,
               description: str) -> dict:
    policy = db.get_policy(ctx.policy_number)
    if not policy or policy["status"] != "active":
        return {"error": "The policy is not active, so a claim cannot be filed."}
    if claim_type not in CLAIM_TYPES:
        return {"error": f"claim_type must be one of {CLAIM_TYPES}."}
    hospital_name = _clean(hospital_name, 120)
    if not hospital_name:
        return {"error": "The hospital name is required."}
    try:
        amount = int(amount_inr)
    except (TypeError, ValueError):
        return {"error": "amount_inr must be a whole number of rupees."}
    if amount <= 0 or amount > policy["sum_insured_inr"]:
        return {"error": f"Amount must be between 1 and the sum insured ({policy['sum_insured_inr']})."}
    if claim_type == "ambulance" and amount > AMBULANCE_LIMIT_INR:
        return {"error": f"Ambulance charges are covered up to {AMBULANCE_LIMIT_INR} rupees per claim."}
    try:
        incident = date.fromisoformat(_clean(incident_date, 10))
    except ValueError:
        return {"error": "incident_date must be YYYY-MM-DD."}
    if incident > date.today():
        return {"error": "The admission or treatment date cannot be in the future."}
    description = _clean(description, 300)
    if not description:
        return {"error": "A short description of the illness or treatment is required."}

    status = "submitted" if amount <= settings.auto_approve_limit_inr else "pending_review"
    claim = db.create_claim(ctx.thread_id, ctx.policy_number, claim_type, hospital_name, amount,
                            incident.isoformat(), description, status)
    claim["estimated_payout_inr"] = estimate_payout(policy, amount)
    claim["documents_needed"] = ["claim form", "discharge summary", "final hospital bill",
                                 "pharmacy bills and prescriptions", "investigation reports"]
    claim["note"] = ("Registered; processed within 5 working days." if status == "submitted" else
                     "Sent to a medical claims adjuster for review. The decision will appear in this chat.")
    db.log_event(ctx.thread_id, "claim_filed", {"id": claim["id"], "amount_inr": amount, "status": status})
    return claim


FUNCTIONS = {
    "get_my_policy": get_my_policy,
    "search_policy_docs": search_policy_docs,
    "get_claim_status": get_claim_status,
    "list_my_claims": list_my_claims,
    "file_claim": file_claim,
}


def execute(name: str, args: dict, ctx: ToolContext) -> dict:
    """Run one tool call from the model and record it in the trace."""
    func = FUNCTIONS.get(name)
    if func is None:
        result = {"error": f"Unknown tool {name}"}
    else:
        allowed = TOOL_SPECS[name]["inputSchema"]["json"]["properties"].keys()
        safe_args = {k: v for k, v in (args or {}).items() if k in allowed}
        try:
            result = func(ctx, **safe_args)
        except TypeError as exc:  # missing or wrong arguments from the model
            result = {"error": f"Bad arguments for {name}: {exc}"}
    db.log_event(ctx.thread_id, "tool_call", {"tool": name, "args": args, "result": result})
    return result


# ---------- knowledge search ----------
def kb_search(query: str, top_k: int = 4) -> list[str]:
    """Retrieve chunks from an Amazon Bedrock Knowledge Base."""
    import boto3

    client = boto3.client("bedrock-agent-runtime", region_name=settings.aws_region)
    response = client.retrieve(knowledgeBaseId=settings.kb_id, retrievalQuery={"text": query})
    return [r["content"]["text"] for r in response["retrievalResults"][:top_k]]


def local_doc_search(query: str, top_k: int = 2) -> list[str]:
    """Small keyword search over data/policy_docs/*.md, split by '##' sections (offline fallback)."""
    words = set(re.findall(r"[a-z0-9-]{3,}", query.lower()))
    sections: list[str] = []
    for path in Path(settings.docs_dir).glob("*.md"):
        sections += [s.strip() for s in path.read_text(encoding="utf-8").split("## ") if s.strip()]
    scored = sorted(((len(words & set(re.findall(r"[a-z0-9-]{3,}", s.lower()))), s) for s in sections),
                    reverse=True)
    return [s for score, s in scored[:top_k] if score > 0]
