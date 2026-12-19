"""Check your AWS setup before switching AGENT_RUNTIME to bedrock.

    python -m scripts.check_bedrock

It calls the model once with the Converse API, and queries the Knowledge Base if KB_ID is set.
"""
import boto3

from app.config import settings


def main() -> None:
    identity = boto3.client("sts", region_name=settings.aws_region).get_caller_identity()
    print(f"Signed in as {identity['Arn']} in {settings.aws_region}")

    runtime = boto3.client("bedrock-runtime", region_name=settings.aws_region)
    for model_id in sorted({settings.model_id, settings.triage_model_id}):
        response = runtime.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Reply with the single word: ready"}]}],
            inferenceConfig={"maxTokens": 10},
        )
        text = response["output"]["message"]["content"][0]["text"]
        print(f"Model {model_id}: {text.strip()!r}")

    if settings.kb_id:
        agent_runtime = boto3.client("bedrock-agent-runtime", region_name=settings.aws_region)
        results = agent_runtime.retrieve(knowledgeBaseId=settings.kb_id,
                                         retrievalQuery={"text": "Is cataract surgery covered?"})
        print(f"Knowledge Base {settings.kb_id}: {len(results['retrievalResults'])} results")
    else:
        print("KB_ID not set: the coverage agent will use the local docs in data/policy_docs.")

    print(f"Guardrail: {settings.guardrail_id or 'not set'}")
    print("All good. Set AGENT_RUNTIME=bedrock in .env.")


if __name__ == "__main__":
    main()
