"""Settings, read from environment variables (and a local .env file)."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    # "bedrock" = real Amazon Bedrock models, "mock" = offline rule-based agents
    agent_runtime: str = os.getenv("AGENT_RUNTIME", "mock").lower()
    aws_region: str = os.getenv("AWS_REGION", "us-east-1")
    model_id: str = os.getenv("MODEL_ID", "us.amazon.nova-pro-v1:0")
    # Optional: a cheaper/faster model just for routing
    triage_model_id: str = os.getenv("TRIAGE_MODEL_ID", "") or os.getenv("MODEL_ID", "us.amazon.nova-pro-v1:0")
    kb_id: str = os.getenv("KB_ID", "")                  # Bedrock Knowledge Base ID (optional)
    guardrail_id: str = os.getenv("GUARDRAIL_ID", "")    # Bedrock Guardrail ID (optional)
    guardrail_version: str = os.getenv("GUARDRAIL_VERSION", "1")
    auto_approve_limit_inr: int = int(os.getenv("AUTO_APPROVE_LIMIT_INR", "50000"))
    db_path: str = os.getenv("DB_PATH", str(BASE_DIR / "claims.db"))
    max_message_chars: int = int(os.getenv("MAX_MESSAGE_CHARS", "2000"))
    history_turns: int = int(os.getenv("HISTORY_TURNS", "8"))
    docs_dir: Path = BASE_DIR / "data" / "policy_docs"
    seed_file: Path = BASE_DIR / "data" / "seed.json"


settings = Settings()
