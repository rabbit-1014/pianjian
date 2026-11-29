"""Companion client for the loopback service owned by the desktop app."""
import json
import time
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from uuid import UUID, uuid5


_MAX_REPLY_BYTES = 16 * 1024 * 1024
_ACTIVE = {"queued", "extracting", "building", "running", "cancel_requested"}
_TASK_FAILURE_CODES = frozenset({
    "intake_failed", "platform_request_failed", "identity_stream_cid_mismatch",
    "audio_stream_unavailable", "processing_failed",
    "model_auth_failed", "model_balance_insufficient", "model_rate_limited",
    "speech_key_missing", "speech_auth_failed", "speech_balance_insufficient",
    "speech_rate_limited", "speech_service_unavailable", "transcription_timeout",
})
_LABELS = {
    "queued": "已排队", "extracting": "正在读取视频", "building": "正在整理成果",
    "running": "正在整理成果", "cancel_requested": "正在取消",
    "available": "成果已保存，可打开核对", "partial": "已保存部分成果，还有缺口",
    "needs_clarification": "已有答复，还需要确认", "unsupported": "这次要求暂时无法完成",
    "failed": "处理未成功", "canceled": "已取消", "interrupted": "处理已中断，结果未确认",
    "unknown": "状态待确认",
}


class BridgeError(Exception):
    """A safe machine-readable code; never includes tokens or response bodies."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class AuthenticationRequired(BridgeError):
    pass


class SubmissionUnknown(BridgeError):
    def __init__(self, request_id):
        self.request_id = request_id
        super().__init__("submission_unknown")


class SubmissionRejected(BridgeError):
    """The server explicitly confirmed no task was admitted."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BridgeError("redirect_refused")


def _identity(value):
    try:
        canonical = str(UUID(value)) if isinstance(value, str) else ""
    except (ValueError, TypeError, AttributeError):
        canonical = ""
    if not canonical or value.lower() != canonical:
        raise BridgeError("invalid_uuid")
    return canonical


def _copy(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def _safe_code(value, fallback="request_rejected"):
    return value if (isinstance(value, str) and 0 < len(value) <= 100
                     and all(c.isascii() and (c.isalnum() or c == "_") for c in value)) else fallback


def safe_failure_code(value):
    """Only a fixed failure catalog crosses into saved desktop state or its UI."""
    return value if isinstance(value, str) and value in _TASK_FAILURE_CODES else "processing_failed"


class BridgeClient:
    def __init__(self, base_url, opener=None):
        url = urlsplit(base_url)
        if (url.scheme != 'http' or url.netloc != f'127.0.0.1:{url.port}'
                or not url.port or url.path != '/' or url.query or url.fragment):
            raise BridgeError('backend_invalid_url')
        self._origin = f'http://{url.netloc}'
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirect())
        self._cookies = CookieJar()
        self._connected = False
        self._submissions = {}
        self._missing_after_read = set()

    def _disconnect(self):
        self._connected = False
        self._cookies.clear()

    def _json_request(self, path, body=None):
        if not self._connected:
            raise AuthenticationRequired("local_session_required")
        if (not isinstance(path, str) or not path.startswith("/api/bridge/")
                or "#" in path or "\\" in path):
            raise BridgeError("route_not_admitted")
        request = Request(self._origin + path,
                          data=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                          headers={"Accept": "application/json", "Content-Type": "application/json", "Origin": self._origin},
                          method="GET" if body is None else "POST")
        self._cookies.add_cookie_header(request)
        response = None
        try:
            response = self._opener.open(request, timeout=12)
            final = urlsplit(response.geturl())
            if f'{final.scheme}://{final.netloc}' != self._origin:
                raise BridgeError("redirect_refused")
            status = response.status
            raw = response.read(_MAX_REPLY_BYTES + 1)
            if len(raw) > _MAX_REPLY_BYTES:
                raise BridgeError("response_too_large")
            try:
                value = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise BridgeError("invalid_json_response") from None
            if status != 200 or not isinstance(value, dict):
                if status in {401, 403}:
                    self._disconnect()
                    raise AuthenticationRequired("local_session_required")
                raise BridgeError("invalid_response")
            self._cookies.extract_cookies(response, request)
            return value
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read(4096))
            except (ValueError, OSError):
                detail = {}
            finally:
                exc.close()
            if exc.code in {401, 403}:
                self._disconnect()
                raise AuthenticationRequired("local_session_required") from None
            if isinstance(detail, dict) and (
                    detail.get("admission") == "rejected_before_create" or exc.code in {400, 404, 405, 422}):
                raise SubmissionRejected(_safe_code(detail.get("detail"))) from None
            raise BridgeError("http_response_unconfirmed") from None
        except (URLError, TimeoutError, OSError):
            raise BridgeError("local_service_unavailable") from None
        finally:
            if response is not None:
                response.close()

    def connect(self):
        """Obtain the same session the normal workbench receives from its root."""
        self._disconnect()
        # A companion-only launch may be the first request to load the local runtime.
        # Allow its cold preparation to finish within the host's 65-second RPC window.
        deadline = time.monotonic() + 55
        while True:
            entry = Request(self._origin + '/')
            try:
                with self._opener.open(entry, timeout=8) as response:
                    self._cookies.extract_cookies(response, entry)
                    state = response.headers.get('X-VAA-Desktop-State')
            except (URLError, TimeoutError, OSError):
                raise BridgeError('local_service_unavailable') from None
            if any(cookie.name == 'vaa_purpose_session' for cookie in self._cookies):
                self._connected = True
                return {'connected': True}
            if state == 'setup':
                raise BridgeError('model_setup_required')
            if state != 'preparing' or time.monotonic() >= deadline:
                raise AuthenticationRequired('local_session_unavailable')
            time.sleep(0.6)

    def submit(self, source, user_request, request_id, allow_local_audio_read,
               allow_model_text, allow_local_video_read=False, allow_model_images=False,
               retry_unobserved=False):
        """Replay only an explicitly retried, unobserved identity with the same body."""
        identity = _identity(request_id)
        permissions = (allow_local_audio_read, allow_model_text,
                       allow_local_video_read, allow_model_images)
        if any(type(flag) is not bool for flag in permissions):
            raise BridgeError("invalid_permission")
        if allow_local_audio_read is not True or allow_model_text is not True:
            raise SubmissionRejected("flow_permission_required")
        if (not isinstance(source, str) or not source.strip()
                or not isinstance(user_request, str) or not 1 <= len(user_request.strip()) <= 4000):
            raise SubmissionRejected("invalid_flow_request")
        body = {"request_id": identity, "source": source, "user_request": user_request,
                "output_kind": "structured_notes", "allow_local_audio_read": allow_local_audio_read,
                "allow_model_text": allow_model_text, "allow_local_video_read": allow_local_video_read,
                "allow_model_images": allow_model_images}
        old = self._submissions.get(identity)
        if old is not None:
            if old["body"] != body:
                raise BridgeError("request_id_conflict")
            if "reply" in old:
                return _copy(old["reply"])
            if not (retry_unobserved and identity in self._missing_after_read
                    and isinstance(old["error"], SubmissionUnknown)):
                raise old["error"]
        self._missing_after_read.discard(identity)
        if not self._connected:
            raise AuthenticationRequired("local_session_required")
        attempt = {"body": body, "error": SubmissionUnknown(identity)}
        self._submissions[identity] = attempt
        try:
            result = self._json_request("/api/bridge/flows", body)
            expected = {"flow_id": identity, "source_job_id": str(uuid5(UUID(identity), "source")),
                        "notes_job_id": str(uuid5(UUID(identity), "notes"))}
            if (any(result.get(key) != value for key, value in expected.items())
                    or not isinstance(result.get("state"), str)):
                raise BridgeError("submission_response_mismatch")
            attempt["reply"] = _copy(result)
            return result
        except (AuthenticationRequired, SubmissionRejected) as exc:
            attempt["error"] = exc
            raise
        except BridgeError:
            raise attempt["error"] from None

    def state(self):
        """Fetch metadata without loading every saved source or candidate."""
        value = self._json_request("/api/bridge/state?include_sources=false")
        if (not isinstance(value.get("scope_id"), str)
                or any(not isinstance(value.get(name), list) for name in ("flows", "jobs"))
                or any(not isinstance(row, dict) for name in ("flows", "jobs") for row in value[name])):
            raise BridgeError("invalid_state_response")
        return {key: value[key] for key in ("scope_id", "flows", "jobs")}

    def _candidate(self, identity):
        value = self._json_request("/api/bridge/outputs/" + identity)
        result = value.get("result")
        if (value.get("job_id") != identity or value.get("state") != "available"
                or value.get("result_available") is not True or not isinstance(result, dict)
                or not isinstance(result.get("markdown"), str) or not result["markdown"].strip()):
            raise BridgeError("result_unavailable")
        status = value.get("solution_status")
        gaps = value.get("solution_gaps", [])
        if (not isinstance(gaps, list)
                or any(not isinstance(g, dict) or not isinstance(g.get("description"), str)
                       or type(g.get("required")) is not bool for g in gaps)
                or status not in {None, "ready", "partial", "needs_clarification", "unsupported"}
                or status in {"partial", "needs_clarification", "unsupported"} and not gaps
                or status == "ready" and any(g["required"] for g in gaps)):
            raise BridgeError("invalid_result_response")
        return value

    def status_for(self, flow_id, notes_job_id):
        flow_id, notes_job_id = _identity(flow_id), _identity(notes_job_id)
        value = self.state()
        flows = [row for row in value["flows"] if row.get("flow_id") == flow_id]
        jobs = [row for row in value["jobs"] if row.get("job_id") == notes_job_id]
        if not flows and not jobs:
            self._missing_after_read.add(flow_id)
            raise BridgeError("flow_not_found")
        self._missing_after_read.discard(flow_id)
        if len(flows) != 1 or len(jobs) > 1:
            raise BridgeError("flow_child_mismatch")
        flow = flows[0]
        if flow.get("notes_job_id") != notes_job_id:
            raise BridgeError("flow_child_mismatch")
        state = flow.get("state", "unknown")
        failure = flow.get("error_code")
        result_id, partial, gaps = None, False, []
        # The authoritative flow's failure, cancellation or uncertainty must
        # not be overwritten by a late available child.
        if state in {"queued", "extracting", "building", "running", "available"} and jobs:
            child_state = jobs[0].get("state", "unknown")
            if state == "available" and child_state == "available":
                selected = self._candidate(notes_job_id)
                state = selected.get("solution_status") or "available"
                if state == "ready":
                    state = "available"
                result_id = notes_job_id
                partial = state == "partial"
                gaps = selected.get("solution_gaps", [])
            elif child_state in {"failed", "canceled", "interrupted", "running", "cancel_requested"}:
                state = child_state
                failure = jobs[0].get("error_code")
        if state == "available" and result_id is None:
            state = "unknown"
        if state not in _LABELS:
            state = "unknown"
        status = {"state": state, "label": _LABELS[state], "result_id": result_id,
                  "can_cancel": state in _ACTIVE and state != "cancel_requested",
                  "partial": partial, "gaps": gaps}
        if state in {"failed", "interrupted"}:
            status["error_code"] = safe_failure_code(failure)
        return status

    def fetch_result(self, flow_id, notes_job_id):
        """Read a bounded candidate with pre/post checks; these checks are not atomic."""
        flow_id, notes_job_id = _identity(flow_id), _identity(notes_job_id)

        def checked_state():
            value = self.state()
            flows = [row for row in value["flows"] if row.get("flow_id") == flow_id]
            jobs = [row for row in value["jobs"] if row.get("job_id") == notes_job_id]
            if (len(flows) != 1 or len(jobs) != 1
                    or flows[0].get("notes_job_id") != notes_job_id
                    or flows[0].get("state") != "available"
                    or jobs[0].get("state") != "available"):
                raise BridgeError("result_unavailable")
            return value["scope_id"]

        scope = checked_state()
        candidate = self._candidate(notes_job_id)
        markdown = candidate["result"]["markdown"]
        if len(markdown.encode("utf-8")) > 128 * 1024:
            raise BridgeError("result_too_large")
        if len(json.dumps(candidate.get("solution_gaps", []), ensure_ascii=False).encode("utf-8")) > 64 * 1024:
            raise BridgeError("result_too_large")
        if checked_state() != scope or self._candidate(notes_job_id) != candidate:
            raise BridgeError("result_changed")
        state = candidate.get("solution_status") or "available"
        if state == "ready":
            state = "available"
        return {"result_id": notes_job_id, "state": state, "partial": state == "partial",
                "gaps": _copy(candidate.get("solution_gaps", [])), "markdown": markdown}

    def cancel(self, flow_id, job_id=None):
        flow_id = _identity(flow_id)
        body = {"flow_id": flow_id} if job_id is None else {"job_id": _identity(job_id)}
        return self._json_request("/api/bridge/cancel", body)

