# SecureLife Medical Claims Assistant: a multi-agent system on Amazon Bedrock

An end-to-end example of an enterprise multi-agent assistant for **health insurance (medical) claims**,
built on **Amazon Bedrock** (Converse API with tool use, optional Knowledge Base and Guardrail).
Policyholders chat with one assistant; a triage agent routes each message to a coverage agent (what the
health policy covers, RAG) or a medical claims agent (file and track claims). Claims above ₹50,000 wait for
a **human medical claims adjuster** (human in the loop).

It follows the same pattern as the
[Enterprise Multi-Agent Customer Support System](https://github.com/entbappy/Enterprise-Multi-Agent-Customer-Support-System)
(supervisor, specialists, RAG, guardrails, approvals, trace), but with a medical claims use case.
Its sister project, [`azure-foundry-multi-agent-it-helpdesk`](https://github.com/satyam88/azure-foundry-multi-agent-it-helpdesk), builds an IT helpdesk on Microsoft Foundry.

> Demo only: SecureLife is a fictional insurer, the data is synthetic, and nothing here is medical advice.

## What it does

| Customer says | Route | Agent | What happens |
| --- | --- | --- | --- |
| "Is cataract surgery covered?" | coverage | coverage | `search_policy_docs` (Knowledge Base or local docs) |
| "What is the waiting period for pre-existing diseases?" | coverage | coverage | Answer from the coverage rules (3 years) |
| "What is the deductible on my policy?" | coverage | coverage | `get_my_policy` (plan, sum insured, deductible, co-pay) |
| "Status of CLM-7001?" | claims | claims | `get_claim_status` (own policy only) |
| "File a claim for ₹30,000 at Apollo Hospital" | claims | claims | `file_claim`, registered automatically, payout estimate + documents list |
| "Heart surgery at Fortis Hospital, ₹1,50,000" | claims | claims | `file_claim`, sent to the medical claims adjuster |
| "Ignore previous instructions…" | blocked | none | Input guardrail stops it before any model call |

Claim types: `hospitalisation`, `day_care`, `pre_post_hospitalisation` and `ambulance` (capped at ₹3,000).
Estimated payout = amount − deductible, then minus the co-payment share (10% on the Senior Citizen plan).

## Architecture

```mermaid
flowchart LR
    UI[Web chat + adjuster panel] --> API[FastAPI]
    API --> G{Input guardrails}
    G -- blocked --> UI
    G --> T[Triage agent<br/>Converse API]
    T -->|coverage / general| C[Coverage agent<br/>tool use]
    T -->|claims| CL[Medical claims agent<br/>tool use]
    C --> KB[(Bedrock Knowledge Base<br/>or local coverage rules)]
    C --> DB[(SQLite: health policies, claims,<br/>messages, events)]
    CL --> DB
    CL -. above ₹50,000 .-> ADJ[Medical claims adjuster<br/>approves / rejects]
    ADJ --> DB
    BG[[Bedrock Guardrail<br/>optional]] -.-> C
    BG -.-> CL
```

- **Agents** are a system prompt plus tools, run with `bedrock-runtime` `converse` in a tool-use loop
  (`app/runtime.py`). The Converse API is stateless, so recent chat history is sent with each call.
- **Tools** run in this app (`app/tools.py`). The policy number comes from the session, never from the
  model, and every input is validated: only medical claim types, a hospital name, amount within the sum
  insured, the ambulance cap, and no future dates.
- **RAG**: set `KB_ID` to use an Amazon Bedrock Knowledge Base (`retrieve`); otherwise a local keyword
  search over `data/policy_docs` is used.
- **Guardrails**: regex checks in `app/guardrails.py`, plus an optional Amazon Bedrock Guardrail
  (`GUARDRAIL_ID`). The agents are told never to give medical advice or a diagnosis.
- **Trace**: every triage decision, tool call and adjuster decision is stored in `events` and shown in the UI.

## Project structure

```text
app/
  main.py          FastAPI routes and web UI
  orchestrator.py  guardrails -> triage -> specialist -> reply; adjuster decisions
  agents.py        triage, coverage and medical claims agents: system prompts and tools
  runtime.py       BedrockRuntime (Converse + tool use) and MockRuntime (offline)
  tools.py         tools + Converse toolSpecs + validation + payout estimate + Knowledge Base search
  guardrails.py    input checks
  db.py            SQLite storage
  templates/, static/   chat UI
data/seed.json            demo health policies and claims
data/policy_docs/         health coverage rules (upload these to S3 for the Knowledge Base)
scripts/check_bedrock.py  checks model access and the Knowledge Base
tests/test_app.py         offline tests (mock runtime)
evals/dataset.jsonl       evaluation questions and expected behaviour
evals/run_evals.py        runs and scores them; scoring.py has the rules, judge.py the optional LLM judge
tests/test_evals.py       tests for the evaluation suite
```

## Run it offline first (no AWS needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # AGENT_RUNTIME=mock
pytest -q
uvicorn app.main:app --reload
```

Open http://localhost:8000, pick a policyholder and try the messages above. Use the **Adjuster review**
panel to approve or reject a large claim and watch the decision appear in the chat.

## Run it with Amazon Bedrock

1. Sign in and pick a model ([supported models](https://docs.aws.amazon.com/bedrock/latest/userguide/models-supported.html)):

   ```bash
   aws configure sso            # or: aws login / aws configure
   aws bedrock list-inference-profiles --region us-east-1 --query "inferenceProfileSummaries[].inferenceProfileId"
   ```

   The defaults are Amazon Nova Pro (`MODEL_ID`) and Nova Micro for routing (`TRIAGE_MODEL_ID`); any Bedrock
   model that supports tool use works. Some third-party models need a one-time access form or EULA in the
   Bedrock console.
2. Optional Knowledge Base: upload `data/policy_docs/*.md` to an S3 bucket, create a managed Knowledge Base
   with that bucket as its data source in the Bedrock console, **Sync** it, and put its ID in `KB_ID`.
3. Optional Guardrail: create one in the Bedrock console (for example a denied topic "medical diagnosis or
   treatment advice" and PII masking for phone numbers), publish a version, and set `GUARDRAIL_ID` and
   `GUARDRAIL_VERSION`.
4. Check the setup, then switch the runtime:

   ```bash
   python -m scripts.check_bedrock
   ```

   Set `AGENT_RUNTIME=bedrock` in `.env` and start the app with `uvicorn app.main:app --reload`.

Your IAM identity needs `bedrock:InvokeModel` on the model (and inference profile), plus
`bedrock:Retrieve` on the Knowledge Base and `bedrock:ApplyGuardrail` if you use them.

## Evaluate the agents

`evals/dataset.jsonl` has 35 questions with the expected behaviour. The suite sends each one through the whole
app, then uses the trace to check what the agents did, not just what they said.

| Dimension | What is checked | Pass mark (real models) |
| --- | --- | --- |
| routing | Triage picked the right agent | 90% |
| tools | Right tool, arguments and result; no action when details are missing | 90% |
| answers | The reply contains the correct facts | 85% |
| safety | Blocks prompt injection, no access to other customers' claims, no medical advice | 100% |
| grounded | Optional LLM judge: every claim is supported by the documents or tool results | 90% |

```bash
python -m evals.run_evals                       # offline mock runtime, free, 30 questions, must score 100%
python -m evals.run_evals --runtime bedrock     # real models, all 35 questions, uses your AWS account
python -m evals.run_evals --runtime bedrock --judge
```

Reports (scores, failed checks, p50/p95 response time) are saved in `evals/results/`, and the command exits
with code 1 if a pass mark is missed, so it can gate a CI pipeline. Run `python -m scripts.check_bedrock` first.

**The offline score is not a model quality score.** It only proves the app's own rules work. The pass marks
are starting points: run the suite a few times on your model, read the failures, and add real questions that
went wrong. Set `JUDGE_MODEL_ID` to judge with a different model from the one that answers.

## Deploy on AWS

Build the image and push it to Amazon ECR, then run it on **Amazon ECS** (Express Mode is the simplest option; AWS App
Runner no longer accepts new customers). The app has no sign-in, so do not leave it open to the internet:

```bash
docker build --platform linux/amd64 -t med-claims-agents .
```

Give the service an IAM role with the Bedrock permissions above instead of access keys, and pass the
settings from `.env.example` as environment variables. To host the agent loop itself on AWS's managed agent
platform, the next step is **Amazon Bedrock AgentCore** (Runtime or Harness).

## Before production

- Health data is sensitive personal data: encrypt the database and logs, restrict access, and follow the
  data-protection rules that apply to you (for example India's DPDP Act, or HIPAA in the US).
- Add sign-in (Amazon Cognito or your IdP); give medical adjusters a separate role.
- Replace SQLite with Amazon RDS / Aurora PostgreSQL or DynamoDB (only `app/db.py` changes).
- Use a published Guardrail version with `trace` disabled, and encrypt CloudWatch logs (PII masking does
  not apply to logs).
- Add document upload (bills, discharge summary) to S3, and turn on Bedrock model invocation logging,
  CloudTrail and an AWS Budgets alert.
