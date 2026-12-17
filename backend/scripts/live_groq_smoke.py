"""Prepared bounded smoke test. Run only after explicit authorisation to spend live tokens."""
import argparse
import asyncio
from dataclasses import asdict
import json
from app.core.config import get_settings
from app.llm.service import LLMService, LLMCallBudget
from app.services.assistant_service import IntentResult


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-live', action='store_true')
    args = parser.parse_args()
    if not args.allow_live:
        parser.error('Explicit --allow-live is required; this calls the configured live Groq model once.')
    config = get_settings()
    if not config.GROQ_API_KEY.get_secret_value():
        parser.error('Configure GROQ_API_KEY locally first.')
    result = await LLMService(config).generate_structured(
        system_prompt='Classify a Z-Test question using the permitted intent enum. Return no other fields.',
        user_prompt='What is my application health score?', schema=IntentResult,
        purpose='authorised_live_smoke', budget=LLMCallBudget(max_calls=1),
        max_tokens=128, max_retries=0, timeout_seconds=15)
    print(json.dumps(dict(result=result.parsed.model_dump(), actual_usage=asdict(result.usage)), indent=2))


if __name__ == '__main__':
    asyncio.run(main())
