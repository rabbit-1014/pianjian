"""Direct DeepSeek completions with bounded, cancellable HTTP reception."""
import asyncio
import copy
import json
import math
import os
import re
import time

import httpx
from httpx import AsyncClient

MODEL = "deepseek-v4-pro"
ENDPOINT = "https://api.deepseek.com/chat/completions"
TIMEOUT_SECONDS = 300
MAX_TOKENS = 32768
_BODY_LIMIT = 2_000_000
# SSE has per-token JSON envelope overhead; bound wire and returned content separately.
_STREAM_LIMIT = 32_000_000
_MAX_RATE_LIMIT_WAIT = 2
_CANCEL_POLL_SECONDS = .1


class DeepSeekNativeProviderError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON key")
        result[name] = value
    return result


def _invalid_constant(_value):
    raise ValueError("invalid JSON number")


def _loads(value):
    return json.loads(value, object_pairs_hook=_unique, parse_constant=_invalid_constant)


def _safe_usage(value):
    """Retain provider counters without summing cache aliases or estimating."""
    if not isinstance(value, dict):
        return None

    def counter(number):
        return (type(number) is int and number >= 0
                or type(number) is float and math.isfinite(number) and number >= 0)

    safe = {key: value[key] for key in (
        "prompt_tokens", "completion_tokens", "total_tokens",
        "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
        if key in value and counter(value[key])}
    for group, fields in (("prompt_tokens_details", ("cached_tokens",)),
                          ("completion_tokens_details", ("reasoning_tokens",))):
        nested = value.get(group)
        if isinstance(nested, dict):
            counters = {key: nested[key] for key in fields if key in nested and counter(nested[key])}
            if counters:
                safe[group] = counters
    return safe or None


class DeepSeekNativeProvider:
    """Sequential ``complete(system, user) -> str`` over one official endpoint."""

    model_id = MODEL
    timeout_seconds = TIMEOUT_SECONDS

    def __init__(self, *, reasoning_effort="high", credential=None, json_object=True,
                 skill_selection=False, cancelled=None):
        if type(reasoning_effort) is not str or reasoning_effort not in ("low", "high", "max"):
            raise DeepSeekNativeProviderError("invalid_reasoning_effort")
        self._reasoning_effort = reasoning_effort
        self._credential = credential
        self._json_object = json_object
        self._skill_selection = skill_selection
        self._cancelled = cancelled or (lambda: False)
        self.stream = not skill_selection
        self.timeout_seconds = 15 if skill_selection else TIMEOUT_SECONDS
        self._last_call_metrics = None

    @property
    def reasoning_effort(self):
        return self._reasoning_effort

    @property
    def last_call_metrics(self):
        return copy.deepcopy(self._last_call_metrics)

    def complete(self, system, user):
        started = time.monotonic()
        self._last_call_metrics = {
            "status": "running", "error_code": None, "elapsed_seconds": None,
            "request_bytes": None, "model": MODEL,
            "reasoning_effort": None if self._skill_selection else self.reasoning_effort,
            "stream": self.stream, "usage": None, "received": False,
            "network_dispatched": False, "http_status": None, "calls": 0,
            "response_format": None, "response_bytes": 0,
            "failure_stage": None, "failure_reason": None, "retry_reason": None,
        }
        try:
            result = self._complete(system, user)
        except DeepSeekNativeProviderError as exc:
            self._last_call_metrics.update(status="cancelled" if exc.code == "cancelled" else "failed",
                                           error_code=exc.code)
            raise
        except Exception:  # noqa: BLE001 -- never attach an arbitrary exception containing credentials
            self._last_call_metrics.update(status="failed", error_code="unexpected_error",
                                           failure_stage="request", failure_reason="unexpected_error")
            raise DeepSeekNativeProviderError("unexpected_error") from None
        else:
            self._last_call_metrics["status"] = "succeeded"
            return result
        finally:
            self._last_call_metrics["elapsed_seconds"] = time.monotonic() - started

    def _fail(self, code, stage, reason):
        self._last_call_metrics.update(failure_stage=stage, failure_reason=reason)
        raise DeepSeekNativeProviderError(code) from None

    def _check_cancelled(self):
        if self._cancelled():
            self._fail("cancelled", "request", "local_cancellation")

    def _read_payload(self, raw, stage="response_json"):
        try:
            payload = _loads(raw.decode("utf-8"))
        except UnicodeDecodeError:
            self._fail("received_invalid", stage, "invalid_utf8")
        except (ValueError, RecursionError):
            self._fail("received_invalid", stage, "invalid_json")
        if not isinstance(payload, dict):
            self._fail("received_invalid", stage, "invalid_envelope")
        usage = _safe_usage(payload.get("usage"))
        if usage is not None:
            self._last_call_metrics["usage"] = usage
        return payload

    async def _bytes(self, response, limit):
        async for chunk in response.aiter_bytes():
            self._check_cancelled()
            self._last_call_metrics["response_bytes"] += len(chunk)
            if self._last_call_metrics["response_bytes"] > limit:
                self._fail("reply_over_limit", "response_body", "body_limit")
            yield chunk

    async def _json_response(self, response):
        raw = bytearray()
        async for chunk in self._bytes(response, _BODY_LIMIT):
            raw.extend(chunk)
        # DeepSeek may send leading empty keep-alive lines in non-streaming mode.
        payload = self._read_payload(raw)
        choices = payload.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            self._fail("received_invalid", "response_json", "invalid_choices")
        choice = choices[0]
        message = choice.get("message")
        return (message.get("content") if isinstance(message, dict) else None,
                choice.get("finish_reason"))

    async def _sse_response(self, response):
        """Handle data-only SSE, comments, CR/LF framing, fragmented UTF-8 and final usage."""
        pending = bytearray()
        event_data = []
        content = []
        content_bytes = 0
        finish = None
        skip_lf = False
        first_line = True
        async for chunk in self._bytes(response, _STREAM_LIMIT):
            if skip_lf and chunk:
                chunk = chunk[1:] if chunk.startswith(b"\n") else chunk
                skip_lf = False
            pending.extend(chunk)
            while (separator := re.search(br"[\r\n]", pending)) is not None:
                end = separator.start()
                # A CR is itself a line break. Skip an LF split into the next chunk.
                skip_lf = pending[end] == 13 and end + 1 == len(pending)
                width = 2 if pending[end:end+2] == b"\r\n" else 1
                line = bytes(pending[:end])
                del pending[:end+width]
                if first_line:
                    line = line.removeprefix(b"\xef\xbb\xbf")
                    first_line = False
                if line.startswith(b"data:"):
                    data = line[5:]
                    event_data.append(data[1:] if data.startswith(b" ") else data)
                elif not line and event_data:
                    raw = b"\n".join(event_data)
                    event_data.clear()
                    if raw == b"[DONE]":
                        if finish is None:
                            self._fail("received_invalid", "response_stream", "missing_finish")
                        return "".join(content), finish
                    payload = self._read_payload(raw, "response_stream")
                    choices = payload.get("choices")
                    # Some compatible gateways provide a final usage-only event.
                    if choices == [] and _safe_usage(payload.get("usage")) is not None:
                        continue
                    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                        self._fail("received_invalid", "response_stream", "invalid_choices")
                    choice = choices[0]
                    delta = choice.get("delta")
                    if choice.get("index", 0) != 0 or not isinstance(delta, dict):
                        self._fail("received_invalid", "response_stream", "invalid_delta")
                    part = delta.get("content")
                    if part is not None:
                        if not isinstance(part, str) or (finish is not None and part):
                            self._fail("received_invalid", "response_stream", "invalid_delta")
                        try:
                            content_bytes += len(part.encode("utf-8"))
                        except UnicodeEncodeError:
                            self._fail("received_invalid", "response_stream", "invalid_utf8")
                        if content_bytes > _BODY_LIMIT:
                            self._fail("reply_over_limit", "response_stream", "content_limit")
                        content.append(part)
                    end_reason = choice.get("finish_reason")
                    if end_reason is not None:
                        if finish is not None:
                            self._fail("received_invalid", "response_stream", "duplicate_finish")
                        finish = end_reason
        # No partial output is delivered, even if a stop chunk arrived before disconnection.
        self._fail("received_invalid", "response_stream", "incomplete_stream")

    async def _request(self, body, key):
        # No environment proxy, redirects or transport-level automatic retries.
        async with AsyncClient(trust_env=False, follow_redirects=False,
                               timeout=self.timeout_seconds) as client:
            for attempt in range(2):
                self._check_cancelled()
                self._last_call_metrics.update(network_dispatched=True, calls=attempt+1,
                    received=False, http_status=None, usage=None, response_bytes=0, response_format=None)
                delay = None
                async with client.stream("POST", ENDPOINT, content=body, headers={
                        "Authorization": "Bearer " + key, "Content-Type": "application/json",
                        "Accept-Encoding": "identity"}) as response:
                    self._last_call_metrics.update(received=True, http_status=response.status_code)
                    if not 200 <= response.status_code < 300:
                        # Only an explicit rate-limit rejection is eligible; 5xx and
                        # ambiguous/partial replies are never replayed.
                        retry_after = response.headers.get("Retry-After", "1")
                        if (response.status_code == 429 and attempt == 0 and not self._skill_selection
                                and retry_after.isascii() and retry_after.isdigit()
                                and len(retry_after) <= 3 and int(retry_after) <= _MAX_RATE_LIMIT_WAIT):
                            delay = int(retry_after)
                        else:
                            self._fail("http_rejected", "response_headers", "http_rejected")
                    elif response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() == "text/event-stream":
                        self._last_call_metrics["response_format"] = "sse"
                        return await self._sse_response(response)
                    else:
                        self._last_call_metrics["response_format"] = "json"
                        return await self._json_response(response)
                self._last_call_metrics["retry_reason"] = "http_429"
                await asyncio.sleep(delay)

    async def _cancellable_request(self, body, key):
        task = asyncio.create_task(self._request(body, key))
        deadline = time.monotonic() + self.timeout_seconds
        try:
            while True:
                self._check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._fail("received_invalid" if self._last_call_metrics["received"] else
                        "request_outcome_unknown", "transport", "deadline_exceeded")
                done, _ = await asyncio.wait({task}, timeout=min(_CANCEL_POLL_SECONDS, remaining))
                self._check_cancelled()
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _complete(self, system, user):
        self._check_cancelled()
        key = (self._credential() if self._credential is not None
               else os.environ.get("DEEPSEEK_API_KEY", "")).strip()
        if not key:
            raise DeepSeekNativeProviderError("api_key_missing")
        if (not isinstance(system, str) or (self._json_object and not system.strip())
                or not isinstance(user, str) or not user.strip()):
            raise DeepSeekNativeProviderError("invalid_input")
        if key in system or key in user:
            raise DeepSeekNativeProviderError("secret_in_input")
        try:
            payload = {"model": MODEL, "messages": [
                {"role": "system", "content": system}, {"role": "user", "content": user}],
                "thinking": {"type": "disabled" if self._skill_selection else "enabled"},
                "max_tokens": 384 if self._skill_selection else MAX_TOKENS, "stream": self.stream}
            if self.stream:
                payload["stream_options"] = {"include_usage": True}
            if not self._skill_selection:
                payload["reasoning_effort"] = self.reasoning_effort
            if self._json_object:
                payload["response_format"] = {"type": "json_object"}
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self._last_call_metrics["request_bytes"] = len(body)
        except Exception:  # noqa: BLE001 -- preparation errors must not expose the Authorization header
            raise DeepSeekNativeProviderError("request_preparation_failed") from None

        try:
            content, finish = asyncio.run(self._cancellable_request(body, key))
        except DeepSeekNativeProviderError:
            raise
        except (httpx.HTTPError, OSError, ValueError, UnicodeError) as exc:
            # Fixed categories only: transport exceptions may embed request headers or private text.
            code = "received_invalid" if self._last_call_metrics["received"] else "request_outcome_unknown"
            reason = "transport_timeout" if isinstance(exc, httpx.TimeoutException) else "transport_interrupted"
            self._fail(code, "transport", reason)
        if finish != "stop":
            reason = "token_limit" if finish == "length" else "non_stop_finish"
            self._fail("completion_not_finished", "response_completion", reason)
        if not isinstance(content, str) or not content.strip():
            self._fail("received_invalid", "response_completion", "empty_content")
        if key in content:
            raise DeepSeekNativeProviderError("secret_in_reply")
        if self._json_object:
            try:
                parsed = _loads(content)
            except (ValueError, RecursionError):
                self._fail("received_invalid", "completion_json", "invalid_json")
            if not isinstance(parsed, dict):
                self._fail("received_invalid", "completion_json", "invalid_envelope")
            if key in json.dumps(parsed, ensure_ascii=False):
                raise DeepSeekNativeProviderError("secret_in_reply")
        self._check_cancelled()
        return content  # Never return, persist, or attach reasoning_content.
