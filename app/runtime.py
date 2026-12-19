"""Agent runtimes.

BedrockRuntime runs each agent with the Amazon Bedrock Converse API and tool use (boto3).
MockRuntime is a rule-based stand-in so the app and tests run offline, with no AWS account.
Both expose the same two methods: route() and run().
"""
import json
import re
from datetime import date

from . import agents, tools
from .config import settings
from .tools import ToolContext

ROUTE_NAMES = set(agents.ROUTES)


def parse_route(text: str) -> str | None:
    """Pull {"route": "..."} out of the triage agent's reply."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if match:
        try:
            route = str(json.loads(match.group(0)).get("route", "")).lower()
            if route in ROUTE_NAMES:
                return route
        except json.JSONDecodeError:
            pass
    return None


def keyword_route(text: str) -> str:
    """Fallback router used by the mock runtime and when the triage reply is unusable."""
    t = text.lower()
    if re.search(r"\bclm-\w+", t):
        return "claims"
    if re.search(r"^(hi|hello|hey|thanks|thank you)\b", t):
        return "general"
    if re.search(r"\b(how do i|how to|what documents|which documents|is .{0,40} covered|covered)\b", t):
        return "coverage"
    if "claim" in t and re.search(r"\b(file|make|raise|submit|register|lodge|status|track|my claims|"
                                  r"new claim|want to claim)\b", t):
        return "claims"
    return "coverage"


class BedrockRuntime:
    """Runs the agents in app/agents.py with the Converse API."""

    MAX_TOOL_ROUNDS = 5

    def __init__(self):
        import boto3
        from botocore.config import Config

        self.client = boto3.client("bedrock-runtime", region_name=settings.aws_region,
                                   config=Config(retries={"max_attempts": 5, "mode": "adaptive"}))

    def run(self, agent_name: str, prompt: str, ctx: ToolContext) -> str:
        spec = agents.AGENTS[agent_name]
        messages = [{"role": "user", "content": [{"text": prompt}]}]
        request = {
            "modelId": settings.triage_model_id if agent_name == agents.TRIAGE else settings.model_id,
            "system": [{"text": spec["system"]}],
            "messages": messages,
            "inferenceConfig": {"maxTokens": spec["max_tokens"]},  # always set maxTokens explicitly
        }
        if spec["tools"]:
            request["toolConfig"] = {"tools": [{"toolSpec": {"name": n, **tools.TOOL_SPECS[n]}}
                                               for n in spec["tools"]]}
        if settings.guardrail_id and agent_name != agents.TRIAGE:
            request["guardrailConfig"] = {"guardrailIdentifier": settings.guardrail_id,
                                          "guardrailVersion": settings.guardrail_version,
                                          "trace": "disabled"}

        text = ""
        for _ in range(self.MAX_TOOL_ROUNDS):
            response = self.client.converse(**request)
            message = response["output"]["message"]
            messages.append(message)
            text = "".join(block.get("text", "") for block in message["content"])
            if response["stopReason"] == "guardrail_intervened":
                tools.db.log_event(ctx.thread_id, "bedrock_guardrail", {"agent": agent_name})
                return text
            if response["stopReason"] != "tool_use":
                return text
            results = []
            for block in message["content"]:
                if "toolUse" not in block:
                    continue
                call = block["toolUse"]
                output = tools.execute(call["name"], call.get("input") or {}, ctx)
                results.append({"toolResult": {"toolUseId": call["toolUseId"],
                                               "content": [{"json": output}]}})
            messages.append({"role": "user", "content": results})
        return text or "Sorry, I could not finish that request."

    def route(self, prompt: str, ctx: ToolContext, message: str) -> str:
        return parse_route(self.run(agents.TRIAGE, prompt, ctx)) or keyword_route(message)


def _amount(text: str) -> int | None:
    for raw in re.findall(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]{2,})", text.lower()):
        value = int(raw.replace(",", ""))
        if value >= 100:
            return value
    return None


class MockRuntime:
    """Offline, rule-based agents. Same tools and database, no LLM."""

    def route(self, prompt: str, ctx: ToolContext, message: str) -> str:
        return keyword_route(message)

    def run(self, agent_name: str, prompt: str, ctx: ToolContext) -> str:
        message = prompt.rsplit("Current message:", 1)[-1].strip()
        lowered = message.lower()

        if agent_name == agents.CLAIMS:
            found = re.search(r"\b(clm-\w+)", lowered)
            if found:
                result = tools.execute("get_claim_status", {"claim_id": found.group(1)}, ctx)
                if "error" in result:
                    return result["error"]
                return (f"Claim {result['id']} ({result['claim_type']}, ₹{result['amount_inr']:,}) "
                        f"is {result['status']}.")
            if "my claims" in lowered or "list" in lowered:
                claims = tools.execute("list_my_claims", {}, ctx)["claims"]
                lines = [f"- {c['id']}: {c['claim_type']} ₹{c['amount_inr']:,} ({c['status']})" for c in claims]
                return "Your claims:\n" + "\n".join(lines) if lines else "You have no claims yet."
            amount = _amount(message)
            if amount is None:
                return ("To file the claim, please tell me the hospital name, the amount in rupees "
                        "and the treatment.")
            claim_type = ("ambulance" if "ambulance" in lowered
                          else "day_care" if re.search(r"day[- ]?care|cataract|chemo|dialysis", lowered)
                          else "pre_post_hospitalisation" if re.search(r"pre-?hospital|post-?hospital|"
                                                                        r"after discharge|follow-?up", lowered)
                          else "hospitalisation")
            hospital = re.search(r"\b(?:at|in)\s+([A-Z][\w.&' ]{2,60}?(?:Hospital|Clinic|Medical Centre|"
                                 r"Nursing Home)(?:,\s*[A-Z][a-z]+)?)", message)
            result = tools.execute("file_claim", {
                "claim_type": claim_type,
                "hospital_name": hospital.group(1) if hospital else "Not given",
                "amount_inr": amount,
                "incident_date": date.today().isoformat(),
                "description": message[:200]}, ctx)
            if "error" in result:
                return f"I couldn't file the claim: {result['error']}"
            docs = ", ".join(result["documents_needed"])
            if result["status"] == "pending_review":
                return (f"Claim {result['id']} ({claim_type}, ₹{amount:,}) is filed and sent to a medical "
                        f"claims adjuster for review. Estimated payout: ₹{result['estimated_payout_inr']:,}. "
                        f"Please keep these ready: {docs}.")
            return (f"Claim {result['id']} ({claim_type}, ₹{amount:,}) is registered. Estimated payout: "
                    f"₹{result['estimated_payout_inr']:,}. It will be processed within 5 working days. "
                    f"Documents needed: {docs}.")

        # Coverage agent (and general)
        if re.search(r"^(hi|hello|hey)\b", lowered):
            return "Hello! I can explain your health cover, file a medical claim or check a claim's status."
        if re.search(r"^(thanks|thank you)\b", lowered):
            return "You're welcome!"
        parts = []
        if re.search(r"my policy|my plan|sum insured|deductible|co-?pay|valid", lowered):
            p = tools.execute("get_my_policy", {}, ctx)
            parts.append(f"Your {p['type']} policy {p['policy_number']}: sum insured ₹{p['sum_insured_inr']:,}, "
                         f"deductible ₹{p['deductible_inr']:,}, co-payment {p['copay_percent']}%, "
                         f"valid until {p['valid_until']}.")
        hits = tools.execute("search_policy_docs", {"query": message}, ctx)["results"]
        if hits:
            parts.append("From the policy rules:\n" + "\n\n".join(hits))
        return "\n\n".join(parts) or "I couldn't find that in the policy documents. Shall I connect a human agent?"


def build_runtime():
    if settings.agent_runtime == "bedrock":
        return BedrockRuntime()
    return MockRuntime()
