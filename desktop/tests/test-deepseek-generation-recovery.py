import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "app"))
import deepseek_native_provider as deepseek


class ObservedStream(httpx.AsyncByteStream):
    def __init__(self, chunks, *, hold=None):
        self.chunks, self.hold = chunks, hold
        self.started, self.closed = threading.Event(), threading.Event()

    async def __aiter__(self):
        self.started.set()
        for chunk in self.chunks:
            yield chunk
        if self.hold:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed.set()


def transport(monkeypatch, handler):
    import urllib.request
    def no_live_request(*args, **kwargs):
        raise AssertionError("fixture must never reach the network")
    monkeypatch.setattr(urllib.request, "build_opener", no_live_request)
    client = httpx.AsyncClient
    monkeypatch.setattr(deepseek, "AsyncClient", lambda **kwargs:
                        client(transport=httpx.MockTransport(handler), **kwargs))


def event(delta=None, *, finish=None, usage=None):
    obj = {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
           "usage": usage}
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode() + b"\r\n\r\n"


def test_sse_keepalive_fragmented_json_usage_and_reasoning(monkeypatch):
    wire = (b": keep-alive\r\n\r\n"
            + event({"role": "assistant"})
            + event({"reasoning_content": "private-reasoning"})
            + event({"content": '{"answer":"你好'})
            + event({"content": '"}'})
            + event(finish="stop", usage={"total_tokens": 23, "secret": "private"})
            + b"data: [DONE]\r\n\r\n")
    observed = ObservedStream([wire[i:i+11] for i in range(0, len(wire), 11)])
    def handle(request):
        body = json.loads(request.content)
        assert body["stream"] is True and body["stream_options"]["include_usage"]
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=observed)
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique")
    assert json.loads(provider.complete("JSON please", "question")) == {"answer": "你好"}
    assert observed.closed.is_set()
    metrics = provider.last_call_metrics
    assert metrics["calls"] == 1 and metrics["usage"] == {"total_tokens": 23}
    assert metrics["status"] == "succeeded" and metrics["response_format"] == "sse"
    assert "private" not in repr(metrics)


def test_nonstream_json_with_blank_keepalives(monkeypatch):
    payload = {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
               "usage": {"total_tokens": 3}}
    def handle(request):
        assert json.loads(request.content)["stream"] is False
        return httpx.Response(200, headers={"Content-Type": "application/json"},
            content=b"\n\n\r\n" + json.dumps(payload).encode())
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique", skill_selection=True)
    assert json.loads(provider.complete("JSON please", "question")) == {"ok": True}
    assert provider.last_call_metrics["response_format"] == "json"


@pytest.mark.parametrize("wire, reason", [
    (event({"content": '{"ok":true}'}) + event(finish="stop"), "incomplete_stream"),
    (event({"content": "   "}) + event(finish="stop") + b"data: [DONE]\n\n", "empty_content"),
    (b"data: {not_json_private}\n\n", "invalid_json"),
])
def test_invalid_success_response_never_replays_and_has_safe_reason(monkeypatch, wire, reason):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=wire)
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique")
    with pytest.raises(deepseek.DeepSeekNativeProviderError):
        provider.complete("JSON please", "question-private")
    metrics = provider.last_call_metrics
    assert len(calls) == 1 and metrics["http_status"] == 200
    assert metrics["failure_reason"] == reason and metrics["received"] is True
    assert "private" not in repr(metrics) and "fixture-key" not in repr(metrics)


def test_cancel_while_receiving_closes_stream_without_waiting_for_timeout(monkeypatch):
    cancelled = threading.Event()
    observed = ObservedStream([b": keep-alive\n\n"], hold=True)
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=observed)
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique",
                                               cancelled=cancelled.is_set)
    errors = []
    def request():
        try:
            provider.complete("JSON please", "question")
        except deepseek.DeepSeekNativeProviderError as exc:
            errors.append(exc.code)
    worker = threading.Thread(target=request, daemon=True)
    worker.start()
    assert observed.started.wait(3)
    cancelled.set()
    worker.join(2)
    assert not worker.is_alive()
    assert observed.closed.is_set() and len(calls) == 1 and errors == ["cancelled"]
    assert provider.last_call_metrics["status"] == "cancelled"
    assert provider.last_call_metrics["network_dispatched"] is True


def test_cancel_before_headers_aborts_active_request(monkeypatch):
    cancelled, waiting, aborted = threading.Event(), threading.Event(), threading.Event()
    async def handle(request):
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            aborted.set()
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique",
                                               cancelled=cancelled.is_set)
    errors = []
    def request():
        try:
            provider.complete("JSON please", "question")
        except deepseek.DeepSeekNativeProviderError as exc:
            errors.append(exc.code)
    worker = threading.Thread(target=request, daemon=True)
    worker.start()
    assert waiting.wait(3)
    cancelled.set()
    worker.join(2)
    assert not worker.is_alive() and aborted.is_set() and errors == ["cancelled"]
    assert not provider.last_call_metrics["received"]


def test_cancel_closes_real_loopback_http_connection(monkeypatch):
    cancelled, waiting, disconnected = threading.Event(), threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"e\r\n: keep-alive\n\n\r\n")
            self.wfile.flush()
            waiting.set()
            self.connection.settimeout(3)
            try:
                if self.connection.recv(1) == b"":
                    disconnected.set()
            except ConnectionResetError:
                disconnected.set()
            self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    monkeypatch.setattr(deepseek, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/fixture")
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique",
                                               cancelled=cancelled.is_set)
    errors = []
    def request():
        try:
            provider.complete("JSON please", "fixture")
        except deepseek.DeepSeekNativeProviderError as exc:
            errors.append(exc.code)
    worker = threading.Thread(target=request, daemon=True)
    try:
        worker.start()
        assert waiting.wait(15), (errors, provider.last_call_metrics)
        cancelled.set()
        worker.join(2)
        assert not worker.is_alive() and errors == ["cancelled"]
        assert disconnected.wait(2), "the HTTP client should close the actual socket, not just a local status"
    finally:
        cancelled.set()
        worker.join(2)
        server.shutdown()
        server.server_close()
        server_thread.join(2)


def test_explicit_429_recovery_is_bounded_and_5xx_not_replayed(monkeypatch):
    calls = []
    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "private"})
        return httpx.Response(503, json={"error": "private"})
    transport(monkeypatch, handle)
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique")
    with pytest.raises(deepseek.DeepSeekNativeProviderError, match="http_rejected"):
        provider.complete("JSON please", "question")
    assert len(calls) == 2
    metrics = provider.last_call_metrics
    assert metrics["calls"] == 2 and metrics["http_status"] == 503
    assert metrics["retry_reason"] == "http_429"


def test_cancel_through_ledger_preserves_cancelled_and_never_saves_late_reply(monkeypatch, tmp_path):
    from bridge_contract import BridgeError, BridgeLedger
    from native_notes import NativeClient
    from purpose_app import complete_measured

    class Ledger(BridgeLedger):
        def _master(self, key):
            return {"source_evidence": {"bvid": "BV1Test12345", "page": 1}}, "unchanged"

    identity = str(uuid4())
    ledger = Ledger(tmp_path / "ledger", {})
    ledger.admit(identity, "fixture", "question", allow_model_text=True)
    observed = ObservedStream([b": keep-alive\n\n"], hold=True)
    transport(monkeypatch, lambda request: httpx.Response(200,
        headers={"Content-Type": "text/event-stream"}, stream=observed))
    provider = deepseek.DeepSeekNativeProvider(credential=lambda: "fixture-key-unique",
        cancelled=lambda: ledger.get(identity)["state"] == "cancelled")
    service = SimpleNamespace(ledger=ledger, native_root=tmp_path,
        request_configuration=lambda _: {"model": deepseek.MODEL},
        request_transport=lambda _, prompt: complete_measured(provider, ledger, identity,
            "generation", "JSON please", prompt))
    errors = []
    def run():
        try:
            NativeClient(service, identity).create(model=deepseek.MODEL,
                messages=[{"role": "user", "content": "question"}])
        except BridgeError as exc:
            errors.append(str(exc))
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert observed.started.wait(3)
    ledger.cancel(identity)
    worker.join(2)
    assert not worker.is_alive() and observed.closed.is_set()
    assert errors == ["cancelled"]
    row = ledger.get(identity)
    assert row["state"] == "cancelled" and row.get("error_code") is None
    assert row["model_measurements"]["generation"]["status"] == "cancelled"
    assert not (tmp_path / (identity + ".raw-model.md")).exists()
