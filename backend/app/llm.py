import json
import logging
import re
import threading
import time
from collections import deque
import httpx

from .config import settings

logger = logging.getLogger(__name__)
_request_timestamps: deque[float] = deque()
_request_timestamps_lock = threading.Lock()


def _reserve_provider_request() -> bool:
    now = time.monotonic()
    cutoff = now - 60
    with _request_timestamps_lock:
        while _request_timestamps and _request_timestamps[0] <= cutoff:
            _request_timestamps.popleft()
        if len(_request_timestamps) >= settings.llm_requests_per_minute:
            return False
        _request_timestamps.append(now)
        return True


def configured() -> bool:
    return all((settings.llm_api_key, settings.llm_base_url, settings.llm_model))


async def complete(system_prompt: str, user_prompt: str, max_tokens: int = 180) -> str | None:
    api_key = settings.llm_api_key
    base_url = settings.llm_base_url
    model = settings.llm_model
    if not api_key or not base_url or not model:
        return None
    if not _reserve_provider_request():
        logger.info(
            "Skipping LLM request because the local limit of %s requests per minute was reached",
            settings.llm_requests_per_minute,
        )
        return None

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=2.0)) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "temperature": 0,
                    "max_tokens": max_tokens,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            response.raise_for_status()
            try:
                data = response.json()
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError, ValueError):
                return ""
            return content.strip() if isinstance(content, str) and content.strip() else ""
    except httpx.HTTPStatusError as exc:
        logger.warning("LLM provider returned HTTP %s", exc.response.status_code)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        logger.warning("LLM provider request failed", exc_info=True)
    return None


async def grounded_intent(
    question: str, facts: dict, available: tuple[str, ...]
) -> str | None:
    answer = await complete(
        "Classify the question using only the provided stored match fields. "
        f"Return exactly one of: {', '.join(available)}. Never explain or add facts.",
        json.dumps({"question": question, "stored_stats": facts}, ensure_ascii=False),
        max_tokens=12,
    )
    if answer is None:
        return None
    candidate = answer.strip().strip("`").lower()
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            candidate = str(parsed.get("intent", "")).lower()
    except json.JSONDecodeError:
        pass
    return candidate if candidate in available else None


def deterministic_moderation_allows(text: str) -> bool:
    lowered = " ".join(text.split()).casefold()
    blocked_phrases = (
        "kill yourself",
        "go die",
        "i hope you die",
        "i'll kill you",
        "i will kill you",
        "go back to your country",
        "you are worthless",
        "you're worthless",
        "you are an idiot",
        "you're an idiot",
        "you are a moron",
        "you're a moron",
        "i hate women",
        "i hate men",
        "i hate muslims",
        "i hate christians",
        "i hate jews",
        "i hate hindus",
        "i hate gays",
        "i hate trans people",
        "i hate immigrants",
    )
    if any(term in lowered for term in blocked_phrases):
        return False
    group_threat = re.search(
        r"\b(all|every)\s+(women|men|muslims|christians|jews|hindus|gays|"
        r"trans people|immigrants)\s+(should|deserve to)\s+(die|be killed)\b",
        lowered,
    )
    return group_threat is None


async def moderate_text(text: str) -> bool:
    if not deterministic_moderation_allows(text):
        return False
    result = await complete(
        "Moderate live sports chat. Return JSON only: {\"allowed\": true} or "
        "{\"allowed\": false}. Reject threats, targeted abuse, hate, and encouragement "
        "of self-harm. Allow ordinary sports banter.",
        text,
        max_tokens=20,
    )
    if result is None:
        return deterministic_moderation_allows(text)
    if not result:
        return False
    try:
        data = json.loads(result.strip())
        allowed = data.get("allowed")
        return allowed if isinstance(allowed, bool) else False
    except (json.JSONDecodeError, AttributeError):
        return False
