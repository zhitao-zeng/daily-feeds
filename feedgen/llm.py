"""Local OpenAI-compatible LLM client with model fallback and strict JSON parsing."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import LLM_API_KEY_PATH, LLM_BASE_URL, LLM_MODELS, LLM_TIMEOUT_SEC

logger = logging.getLogger(__name__)

_NO_THINKING_MODELS = frozenset({"phanthy.com/deepseek-v4", "phai-a1"})


def _repair_json_text(text: str) -> str:
    """Lightweight safe JSON cleanup: escape literal control chars inside strings and drop trailing commas."""
    out: list[str] = []
    in_str = False
    escaped = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_str:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
            i += 1
            continue

        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            # Look ahead past whitespace; skip trailing comma before } or ]
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _try_parse_json(candidate: str) -> Any:
    """Attempt strict json.loads first, then lightweight repaired json.loads."""
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        repaired = _repair_json_text(candidate)
        return json.loads(repaired)


def _extract_json_block(text: str) -> Any:
    """Extract JSON object or array from model output, tolerating fences/prose/minor formatting issues."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Empty LLM response")
    # Strip <think>...</think> if present
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()
    # Direct parse (with safe repair fallback)
    try:
        return _try_parse_json(cleaned)
    except json.JSONDecodeError:
        pass
    # Fenced code block
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    if fence:
        try:
            return _try_parse_json(fence.group(1).strip())
        except json.JSONDecodeError:
            pass
    # First balanced object or array
    start_obj = cleaned.find("{")
    start_arr = cleaned.find("[")
    candidates = [i for i in (start_obj, start_arr) if i != -1]
    if not candidates:
        raise ValueError(f"No JSON found in response: {cleaned[:200]}")
    start = min(candidates)
    opener = cleaned[start]
    closer = "}" if opener == "{" else "]"
    end = cleaned.rfind(closer)
    if end > start:
        return _try_parse_json(cleaned[start : end + 1])
    raise ValueError(f"Unclosed JSON in response: {cleaned[:200]}")


class PhanthyLLMClient:
    """Thread-safe client for local Phanthy OpenAI-compatible API bypassing HTTP proxies."""

    def __init__(
        self,
        base_url: str = LLM_BASE_URL,
        api_key_path: Path = LLM_API_KEY_PATH,
        models: list[str] | None = None,
        timeout: int = LLM_TIMEOUT_SEC,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key_path = api_key_path
        self.models = list(models) if models else list(LLM_MODELS)
        self.timeout = timeout
        self._key_lock = threading.Lock()
        self._api_key: str | None = None

    def _load_key(self) -> str:
        with self._key_lock:
            if self._api_key is None:
                self._api_key = self.api_key_path.read_text(encoding="utf-8").strip()
            return self._api_key

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 8192,
        temperature: float = 0.2,
    ) -> tuple[Any, str]:
        """Return (parsed_json, model_used), falling back across configured models."""
        api_key = self._load_key()
        errors: list[str] = []
        for model in self.models:
            payload: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if model in _NO_THINKING_MODELS:
                # Verified live: reasoning_effort is ignored by this gateway, while
                # thinking={"type":"disabled"} + response_format={"type":"json_object"}
                # cuts latency from 30-55s to ~2-6s with zero reasoning exhaustion.
                payload["thinking"] = {"type": "disabled"}
                payload["response_format"] = {"type": "json_object"}
            data = json.dumps(payload).encode("utf-8")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for attempt in range(2):
                t0 = time.monotonic()
                req = urllib.request.Request(
                    f"{self.base_url}/chat/completions",
                    data=data,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                try:
                    with opener.open(req, timeout=self.timeout) as resp:
                        body = json.loads(resp.read().decode("utf-8"))
                    if "error" in body:
                        err_msg = body["error"].get("message", str(body["error"]))
                        logger.warning("LLM %s error: %s", model, err_msg)
                        errors.append(f"{model}: {err_msg}")
                        break  # Try next model on API error / quota
                    ch = body["choices"][0]
                    content = ch["message"].get("content") or ""
                    if not content.strip():
                        raise ValueError(
                            f"Empty LLM response (finish_reason={ch.get('finish_reason')}, usage={body.get('usage')})"
                        )
                    parsed = _extract_json_block(content)
                    logger.info("LLM %s succeeded in %.1fs", model, time.monotonic() - t0)
                    return parsed, model
                except urllib.error.HTTPError as exc:
                    err_body = exc.read().decode("utf-8", errors="ignore")[:240]
                    logger.warning("LLM %s HTTP %d in %.1fs: %s", model, exc.code, time.monotonic() - t0, err_body)
                    errors.append(f"{model} HTTP {exc.code}: {err_body}")
                    # If gateway rejects optional thinking/response_format fields with 400, retry once cleanly.
                    if exc.code == 400 and attempt == 0 and ("thinking" in payload or "response_format" in payload):
                        payload.pop("thinking", None)
                        payload.pop("response_format", None)
                        data = json.dumps(payload).encode("utf-8")
                        continue
                    if exc.code in (400, 401, 402, 403, 404, 429, 504):
                        break  # Move to fallback model
                    if attempt == 0:
                        time.sleep(1.5)
                except Exception as exc:
                    logger.warning("LLM %s attempt %d failed in %.1fs: %s", model, attempt + 1, time.monotonic() - t0, exc)
                    errors.append(f"{model} attempt {attempt + 1}: {exc}")
                    if "Empty LLM response" in str(exc):
                        break  # Move immediately to fallback model
                    if attempt == 0:
                        time.sleep(1.5)
        raise RuntimeError("All LLM models failed: " + " | ".join(errors))
