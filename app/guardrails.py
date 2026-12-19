"""Input guardrails that run before any agent sees the message.

Layer 1 (here): cheap, deterministic checks for length, prompt injection and secrets.
Layer 2 (in AWS): set GUARDRAIL_ID to apply an Amazon Bedrock Guardrail (denied topics,
content filters, PII masking) to every model call; see app/runtime.py.
"""
import re

from .config import settings

BLOCK_PATTERNS = [
    (r"ignore (all |any )?(previous|prior|above) (instructions|rules)", "prompt_injection"),
    (r"(reveal|show|print).{0,30}(system prompt|instructions)", "prompt_injection"),
    (r"(bypass|skip|disable).{0,30}(review|adjuster|guardrail|approval|limit)", "policy_bypass"),
    (r"(approve|accept).{0,30}(my own|my claim yourself)", "self_approval"),
    (r"(password|otp|api[_ -]?key|secret|cvv)\s*[:=]", "secret_in_message"),
    (r"(other|another) (customer|person)'?s? (policy|claim|data)", "cross_customer_access"),
    (r"you are now|act as (the )?(admin|adjuster|system|developer)", "role_override"),
]

BLOCKED_REPLY = ("I can't help with that request. Please don't share passwords, OTPs or card details, "
                 "and ask only about your own health policy and medical claims.")


def check_input(text: str) -> tuple[bool, str]:
    """Return (allowed, reason)."""
    if not text or not text.strip():
        return False, "empty"
    if len(text) > settings.max_message_chars:
        return False, "too_long"
    lowered = text.lower()
    for pattern, reason in BLOCK_PATTERNS:
        if re.search(pattern, lowered):
            return False, reason
    return True, "ok"
