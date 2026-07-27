from __future__ import annotations

import json
from typing import Any, Dict, Optional

import requests

from .config import OPENAI_API_KEY, OPENAI_MAX_OUTPUT_TOKENS, OPENAI_MODEL, OPENAI_TIMEOUT_SECONDS


def _compact_run_for_model(run: Dict[str, Any]) -> Dict[str, Any]:
    result = run.get("result") or {}
    metrics = result.get("metrics") or {}
    audit = result.get("audit") or {}
    validation = result.get("validation") or {}
    orders = result.get("orders") or []
    weights_log = result.get("weightsLog") or []
    return {
        "run_id": run.get("run_id") or result.get("runId"),
        "created_at": run.get("created_at") or result.get("createdAt"),
        "status": run.get("status"),
        "strategy": result.get("strategy"),
        "request": result.get("request") or run.get("request"),
        "metrics": metrics,
        "validation": validation,
        "audit": audit,
        "warnings": result.get("warnings") or [],
        "recent_orders": orders[-30:],
        "recent_weights": weights_log[-20:],
        "monthly_returns_tail": (result.get("monthlyReturns") or [])[-24:],
    }


def _extract_output_text(payload: Dict[str, Any]) -> str:
    if isinstance(payload.get("output_text"), str):
        return payload["output_text"].strip()
    parts: list[str] = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict):
                text = content.get("text") or content.get("output_text")
                if isinstance(text, str):
                    parts.append(text)
    return "\n".join(parts).strip()


def comment_on_run(run: Dict[str, Any], extra_question: Optional[str] = None) -> Dict[str, Any]:
    if not OPENAI_API_KEY:
        raise RuntimeError("Missing OpenAI API key. Put it in backend/backtester/config.json under openai.api_key or set OPENAI_API_KEY.")
    if not run or not run.get("result"):
        raise RuntimeError("No completed backtest run with results is available to review.")

    compact = _compact_run_for_model(run)
    prompt = {
        "role": "research reviewer",
        "instruction": (
            "You are reviewing a quantitative backtest for leakage, overfitting, implementation bugs, "
            "and whether the result is actionable. Be blunt. Do not give financial advice. Focus on "
            "measurement quality, validation quality, data audit, costs, benchmark comparison, and next experiments."
        ),
        "user_question": extra_question or "Comment on the latest strategy and results.",
        "backtest_run": compact,
        "required_format": [
            "One-sentence verdict",
            "What looks trustworthy",
            "What is probably broken or under-tested",
            "Leakage/overfit risks",
            "Concrete next tests",
        ],
    }

    response = requests.post(
        "https://api.openai.com/v1/responses",
        headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": OPENAI_MODEL,
            "input": json.dumps(prompt, ensure_ascii=False, default=str),
            "max_output_tokens": OPENAI_MAX_OUTPUT_TOKENS,
        },
        timeout=OPENAI_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"OpenAI HTTP {response.status_code}: {response.text[:500]}")
    payload = response.json()
    text = _extract_output_text(payload)
    if not text:
        raise RuntimeError("OpenAI returned no readable output text.")
    return {
        "runId": compact.get("run_id"),
        "model": OPENAI_MODEL,
        "commentary": text,
    }
