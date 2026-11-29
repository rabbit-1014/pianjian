"""Serial JSONL desktop controller; importing or restoring never starts work.

stdin: {"id": ..., "command": "submit", "payload": {...}}
stdout: {"id": ..., "ok": true, "snapshot": {...}}, or a safe error code.
The renderer owns explicit refresh timing. EOF leaves admitted backend work alone.
"""
import json
import os
import re
import sys
from pathlib import Path
from uuid import UUID, uuid4, uuid5

# The portable interpreter uses a fixed search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge_client import (AuthenticationRequired, BridgeClient, BridgeError,
                           SubmissionRejected, safe_failure_code)

_ACTIVE = {"pending", "queued", "extracting", "building", "running", "cancel_requested"}
_FINISHED = {"available", "partial", "needs_clarification", "unsupported", "failed", "canceled", "rejected", "interrupted"}
_RESULT = {"available", "partial", "needs_clarification", "unsupported"}
_LABELS = {"idle": "等待提交", "pending": "正在提交，请勿重复发送", "queued": "已排队",
           "extracting": "正在读取视频", "building": "正在整理成果", "running": "正在整理成果",
           "cancel_requested": "正在取消", "available": "成果已保存，可打开核对",
           "partial": "已保存部分成果，还有缺口", "needs_clarification": "已有答复，还需要确认",
           "unsupported": "这次要求暂时无法完成", "failed": "处理未成功", "canceled": "已取消",
           "rejected": "本次提交未被接收", "interrupted": "处理已中断", "unknown": "状态待确认"}


def _copy(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def _code(error, fallback="controller_error"):
    value = getattr(error, "code", None)
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,100}", value) else fallback


def _status(state="idle", result_id=None, gaps=None):
    return {"state": state, "label": _LABELS[state], "result_id": result_id,
            "can_cancel": state in _ACTIVE - {"pending", "cancel_requested"},
            "partial": state == "partial", "gaps": gaps or []}


def _empty(history=None):
    return {"schema_version": 1, "task": None, "source_job_id": None, "admission": "none",
            "status": _status(), "submission_unknown": False, "error": None, "history": history or []}


class Controller:
    def __init__(self, client, state_path):
        self.client = client
        self.state_path = Path(state_path)
        self._connected = False
        self._connecting = False
        self._restore_blocked = False
        self._error = None
        self._record = _empty()
        self._restore()

    def _restore(self):
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self._restore_blocked = True
            self._error = "state_restore_failed"
            return
        try:
            if (not isinstance(raw, dict) or raw.get("schema_version") != 1
                    or not isinstance(raw.get("history"), list)):
                raise ValueError()
            task = raw.get("task")
            if task is not None:
                identity = str(UUID(task["request_id"]))
                if (identity != task["request_id"] or task["flow_id"] != identity
                        or task["notes_job_id"] != str(uuid5(UUID(identity), "notes"))
                        or raw.get("source_job_id") != str(uuid5(UUID(identity), "source"))
                        or not isinstance(task["source"], str) or not isinstance(task["user_request"], str)
                        or raw.get("admission") not in {"pending", "accepted", "unknown", "rejected", "observed"}):
                    raise ValueError()
                raw["status"] = self._validated_status(raw["status"], task)
                if raw["status"]["state"] == "failed":
                    raw["error"] = raw["status"]["error_code"]
                if raw["admission"] in {"pending", "unknown"}:
                    raw["submission_unknown"] = True
                    raw["status"] = _status("unknown")
                elif type(raw.get("submission_unknown")) is not bool:
                    raise ValueError()
            else:
                raw = _empty(raw["history"])
            # The state file contains no cookies, session tokens or client internals.
            self._record = {key: raw[key] for key in _empty()}
        except (KeyError, TypeError, ValueError, AttributeError):
            self._restore_blocked = True
            self._error = "state_restore_failed"

    def _save(self, record):
        if record == self._record:
            return
        temporary = self.state_path.with_name(self.state_path.name + "." + uuid4().hex + ".tmp")
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(record, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.state_path)
        except (OSError, TypeError, ValueError):
            raise BridgeError("state_persistence_failed") from None
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        self._record = record

    def _locked(self):
        return (self._restore_blocked or self._record["submission_unknown"]
                or self._record["task"] is not None and self._record["status"]["state"] not in _FINISHED)

    def snapshot(self):
        return {"connected": self._connected, "connecting": self._connecting,
                "connection_label": "正在连接" if self._connecting else ("已连接" if self._connected else "未连接"),
                "task": _copy(self._record["task"]), "status": _copy(self._record["status"]),
                "busy": self._locked(), "submission_unknown": self._record["submission_unknown"],
                "error": "state_restore_failed" if self._restore_blocked else self._error or self._record["error"]}

    def _connect(self):
        self._connecting = True
        self._connected = False
        try:
            result = self.client.connect()
            if not isinstance(result, dict) or result.get("connected") is not True:
                raise BridgeError("connection_unconfirmed")
            self._connected = True
            if not self._restore_blocked:
                self._error = None
        except Exception as exc:
            self._error = _code(exc)
            raise
        finally:
            self._connecting = False

    def _validated_status(self, value, task):
        if not isinstance(value, dict):
            raise ValueError()
        state, identity = value.get("state"), value.get("result_id")
        gaps = value.get("gaps", [])
        if (state not in _LABELS or type(value.get("can_cancel")) is not bool
                or type(value.get("partial")) is not bool or not isinstance(gaps, list)
                or any(not isinstance(gap, dict) or not isinstance(gap.get("description"), str)
                       or type(gap.get("required")) is not bool for gap in gaps)
                or identity is not None and (identity != task["notes_job_id"] or state not in _RESULT)
                or state in _RESULT and identity is None
                or value["partial"] != (state == "partial")):
            raise ValueError()
        clean = _status(state, identity, _copy(gaps))
        clean["can_cancel"] = clean["can_cancel"] and value["can_cancel"]
        if state in {"failed", "interrupted"}:
            clean["error_code"] = safe_failure_code(value.get("error_code"))
        return clean

    def _submit(self, payload):
        if self._locked():
            raise BridgeError("task_in_progress")
        flags = [payload.get("allow_local_audio_read"), payload.get("allow_model_text"),
                 payload.get("allow_local_video_read", False), payload.get("allow_model_images", False)]
        if any(type(flag) is not bool for flag in flags) or flags[:2] != [True, True]:
            raise BridgeError("flow_permission_required")
        source, user_request = payload.get("source"), payload.get("user_request")
        if (not isinstance(source, str) or not 1 <= len(source.strip()) <= 10000
                or not isinstance(user_request, str) or not 1 <= len(user_request.strip()) <= 4000):
            raise BridgeError("invalid_flow_request")
        if not self._connected:
            raise AuthenticationRequired("local_session_required")
        history = _copy(self._record["history"])
        if self._record["task"] is not None:
            history.append(self._archived())
        prior = history[-1] if history else {}
        prior_task = prior.get("task") or {}
        retry = (prior.get("admission") == "rejected" and prior.get("error") == "flow_not_found"
                 and prior_task.get("source") == source.strip() and prior_task.get("user_request") == user_request.strip()
                 and flags == prior_task.get("permissions", [True, True, False, False]))
        identity = UUID(prior_task["request_id"]) if retry else uuid4()
        if retry:
            history.pop()
        task = {"request_id": str(identity), "source": source.strip(), "user_request": user_request.strip(),
                "flow_id": str(identity), "notes_job_id": str(uuid5(identity, "notes")), "permissions": flags}
        pending = {**_empty(history), "task": task, "source_job_id": str(uuid5(identity, "source")),
                   "admission": "pending", "status": _status("pending"), "submission_unknown": True}
        self._save(pending)  # Durable identity precedes the only dispatch.
        self._error = None
        outcome = _copy(pending)
        try:
            reply = self.client.submit(source=task["source"], user_request=task["user_request"],
                                       request_id=task["request_id"], allow_local_audio_read=flags[0],
                                       allow_model_text=flags[1], allow_local_video_read=flags[2],
                                       allow_model_images=flags[3], **({"retry_unobserved": True} if retry else {}))
            if (not isinstance(reply, dict) or reply.get("flow_id") != task["flow_id"]
                    or reply.get("notes_job_id") != task["notes_job_id"]
                    or reply.get("source_job_id") != pending["source_job_id"]
                    or reply.get("state") not in (_ACTIVE - {"pending"}) | _FINISHED):
                raise BridgeError("submission_response_mismatch")
            outcome.update(admission="accepted", submission_unknown=False, status=_status(reply["state"]))
        except (SubmissionRejected, AuthenticationRequired) as exc:
            outcome.update(admission="rejected", submission_unknown=False, status=_status("rejected"), error=_code(exc))
        except Exception:
            outcome.update(admission="unknown", status=_status("unknown"), error="submission_unknown")
        self._save(outcome)
        if outcome["admission"] == "accepted" and outcome["status"]["state"] in _FINISHED:
            self._refresh()

    def _refresh(self):
        task = self._record["task"]
        # An explicit pre-admission rejection has no backend flow to reconcile.
        if task is None or self._record["admission"] == "rejected":
            return
        try:
            if not self._connected:
                self._connect()
            try:
                value = self.client.status_for(task["flow_id"], task["notes_job_id"])
            except AuthenticationRequired:
                self._connect()
                value = self.client.status_for(task["flow_id"], task["notes_job_id"])
            try:
                status = self._validated_status(value, task)
            except (ValueError, TypeError):
                raise BridgeError("invalid_status_response") from None
            outcome = _copy(self._record)
            unresolved = status["state"] in {"unknown", "pending", "idle"}
            outcome.update(status=status, submission_unknown=unresolved,
                           admission="unknown" if unresolved else "observed",
                           error=status.get("error_code") if status["state"] in {"failed", "interrupted"} else None)
            self._save(outcome)
            self._error = None
        except Exception as exc:
            self._error = _code(exc)
            if self._error in {"local_service_unavailable", "local_session_required", "local_session_unavailable"}:
                self._connected = False
            if self._error == "flow_not_found":
                outcome = _copy(self._record)
                # A completed lookup found neither the flow nor its output. Preserve
                # the exact request for explicit same-ID retry, instead of locking forever.
                missing_submission = outcome["admission"] in {"pending", "unknown"}
                outcome.update(status=_status("rejected" if missing_submission else "interrupted"),
                               submission_unknown=False, admission="rejected" if missing_submission else "observed",
                               error=self._error)
                self._save(outcome)
            elif self._error in {"flow_child_mismatch", "invalid_status_response"}:
                outcome = _copy(self._record)
                outcome.update(status=_status("unknown"), submission_unknown=True,
                               admission="unknown", error=self._error)
                self._save(outcome)

    def _archived(self):
        return {key: _copy(self._record[key]) for key in
                ("task", "source_job_id", "admission", "status", "submission_unknown", "error")}

    def handle(self, command, payload=None):
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise BridgeError("invalid_payload")
        if command == "snapshot":
            pass
        elif command == "connect":
            self._connect()
            self._refresh()
        elif command == "submit":
            self._submit(payload)
        elif command == "refresh":
            self._refresh()
        elif command == "cancel":
            task = self._record["task"]
            if task is None or not self._record["status"]["can_cancel"] or self._record["submission_unknown"]:
                raise BridgeError("task_not_cancelable")
            self.client.cancel(task["flow_id"])
            outcome = _copy(self._record)
            outcome["status"] = _status("cancel_requested")
            self._save(outcome)
        elif command == "open_result":
            task, status = self._record["task"], self._record["status"]
            if (task is None or status["result_id"] != task["notes_job_id"]
                    or status["state"] not in _RESULT or self._record["submission_unknown"]):
                raise BridgeError("result_unavailable")
            confirmed = self.client.status_for(task['flow_id'], task['notes_job_id'])
            if confirmed.get('result_id') != status['result_id']:
                raise BridgeError('result_unavailable')
        elif command == "new_task":
            if self._locked():
                raise BridgeError("task_in_progress")
            history = _copy(self._record["history"])
            if self._record["task"] is not None:
                history.append(self._archived())
            self._save(_empty(history))
            self._error = None
        else:
            raise BridgeError("unknown_command")
        return self.snapshot()

    def dispatch(self, message):
        identity = message.get("id") if isinstance(message, dict) else None
        try:
            if not isinstance(message, dict) or not isinstance(message.get("command"), str):
                raise BridgeError("invalid_request")
            if message["command"] == "fetch_result":
                payload = message.get("payload", {})
                task, status = self._record["task"], self._record["status"]
                if payload != {}:
                    raise BridgeError("invalid_payload")
                if (task is None or self._restore_blocked or self._record["submission_unknown"]
                        or status["state"] in {"unknown", "cancel_requested", "canceled"}
                        or not self._connected):
                    raise BridgeError("result_unavailable")
                result = self.client.fetch_result(task["flow_id"], task["notes_job_id"])
                if not isinstance(result, dict) or result.get("result_id") != task["notes_job_id"]:
                    raise BridgeError("result_unavailable")
                try:
                    status = self._validated_status({**result, "can_cancel": False}, task)
                except (TypeError, ValueError):
                    raise BridgeError("invalid_result_response") from None
                if (status["state"] not in _RESULT or not isinstance(result.get("markdown"), str)
                        or not result["markdown"].strip()
                        or len(result["markdown"].encode("utf-8")) > 128 * 1024):
                    raise BridgeError("invalid_result_response")
                outcome = _copy(self._record)
                outcome.update(status=status, admission="observed", submission_unknown=False, error=None)
                response = {"id": identity, "ok": True, "snapshot": {**self.snapshot(), "status": status},
                            "result": result}
                if len(json.dumps(response, ensure_ascii=False).encode("utf-8")) > 900 * 1024:
                    raise BridgeError("result_too_large")
                self._save(outcome)
                response["snapshot"] = self.snapshot()
                return response
            snapshot = self.handle(message["command"], message.get("payload"))
            return {"id": identity, "ok": True, "snapshot": snapshot}
        except Exception as exc:
            return {"id": identity, "ok": False, "error": _code(exc), "snapshot": self.snapshot()}


def run_protocol(controller, input_stream, output_stream):
    for line in input_stream:
        try:
            message = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            reply = {"id": None, "ok": False, "error": "invalid_json"}
        else:
            reply = controller.dispatch(message)
        output_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
        output_stream.flush()


if __name__ == "__main__":
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    run_protocol(Controller(BridgeClient(sys.argv[1]), sys.argv[2]), sys.stdin, sys.stdout)
