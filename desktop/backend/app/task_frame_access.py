"""A one-shot frame tool for explicit task times, using the existing capture/transport.

The caller supplies the current, verified media permissions through ``binding``.
No ledger lifecycle or model-dispatch counter is changed here.  Public metadata
never includes a file path; ``asset`` returns verified JPEG bytes to the owner.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import re
import threading
import time
from pathlib import Path
from uuid import UUID

from bridge_contract import BridgeError, atomic, digest
from frame_capture import FrameCaptureError, _frame_valid, _requested_times, _source
from PIL import Image, UnidentifiedImageError
from saved_region_transport import MODEL, RegionTransportError, _usage

_PERMISSIONS = ("allow_local_video_read", "allow_model_images")
_INTENT = "task-frame-intent.json"
_ATTEMPT = "task-frame-attempt.json"
_PROOF = "task-frame-proof.json"
_REQUEST = "task-frame-request.json"
_REPLY = "task-frame-raw-reply.json"
_RESULT = "task-frame-result.json"
_TERMINAL = {"not_dispatched", "received_invalid", "rejected", "outcome_unknown"}


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _saved_hash(path):
    try:
        return _hash(path.read_bytes())
    except OSError:
        raise BridgeError("task_frame_saved_result_missing") from None


def _read(path, *, limit=4_000_000):
    try:
        raw = path.read_bytes()
        if len(raw) > limit:
            raise ValueError()
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()  # noqa: TRY004 -- invalid stored JSON shape shares the safe parse failure
        return value
    except (OSError, ValueError, UnicodeError):
        raise BridgeError("task_frame_saved_result_invalid") from None


class TaskFrameAccess:
    def __init__(self, root: Path, *, binding: callable, ledger, capture=None, transport=None):
        self.root = Path(root).absolute()
        self.binding, self.ledger = binding, ledger
        if capture is None:
            from frame_capture import capture_frames
            capture = capture_frames
        if transport is None:
            from saved_region_transport import transport
        self.capture, self.transport = capture, transport
        self._lock = threading.RLock()
        self._known = {}

    def _directory(self, identity):
        try:
            if not isinstance(identity, str) or str(UUID(identity)) != identity:
                raise ValueError()
        except (ValueError, TypeError):
            raise BridgeError("task_frame_invalid_identity") from None
        directory = self.root / identity
        self._safe(directory)
        return directory

    def _safe(self, path):
        if str(self.root).startswith(("\\\\", "//")):
            raise BridgeError("task_frame_path_scope_changed")
        for part in (path, *path.parents):
            if part.is_symlink() or part.is_junction():
                raise BridgeError("task_frame_path_scope_changed")
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise BridgeError("task_frame_path_scope_changed")
        return path

    def _binding(self, identity):
        value = self.binding(identity)
        if (not isinstance(value, dict) or value.get("request_id") != identity
                or not isinstance(value.get("owner"), str) or not value["owner"]
                or not isinstance(value.get("source_id"), str) or not value["source_id"]
                or not isinstance(value.get("source_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", value["source_sha256"])):
            raise BridgeError("task_frame_binding_invalid")
        return copy.deepcopy(value)

    def _checkpoint(self, identity, *, material=None, expected=None):
        if expected is not None and (not isinstance(expected, dict) or not {
                "owner", "source_id", "source_sha256", "scope_sha256", "material_sha256"}.issubset(expected)):
            raise BridgeError("task_frame_saved_result_invalid")
        binding = self._binding(identity)
        row = self.ledger.get(identity)
        if row.get("state") == "cancelled":
            raise BridgeError("cancelled")
        if (row.get("request_id") != identity or row.get("owner") != binding["owner"]
                or row.get("master_id") != binding["source_id"]
                or row.get("master_sha256") != binding["source_sha256"]):
            raise BridgeError("task_frame_identity_changed")
        current = self.ledger.material(identity)
        if self.ledger.get(identity).get("state") == "cancelled":
            raise BridgeError("cancelled")
        if (any(binding.get(key) is not True for key in _PERMISSIONS)
                or (expected is not None and digest(binding) != expected["scope_sha256"])):
            raise BridgeError("task_frame_scope_changed")
        if material is not None and digest(current) != digest(material):
            raise BridgeError("task_frame_source_changed")
        if expected is not None and (digest(current) != expected["material_sha256"]
                or any(binding[key] != expected[key] for key in ("owner", "source_id", "source_sha256"))):
            raise BridgeError("task_frame_source_changed")
        return binding, current

    def _intent(self, identity, binding, material, times, question):
        try:
            source, duration = _source(material)
            times = _requested_times(times, duration)
        except FrameCaptureError as exc:
            raise BridgeError("task_frame_" + exc.code) from None
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise BridgeError("task_frame_question_invalid")
        return {"schema_version": 1, "request_id": identity, "owner": binding["owner"],
                "source_id": binding["source_id"], "source_sha256": binding["source_sha256"],
                "scope_sha256": digest(binding), "material_sha256": digest(material),
                "source": source, "duration_seconds": duration, "times": times,
                "question": question, "model": MODEL, "automatic_retry": False}

    def _frames(self, directory, proof, intent):
        frames = proof.get("frames")
        if (proof.get("state") != "available" or proof.get("source") != intent["source"]
                or proof.get("requested_seconds") != intent["times"]
                or proof.get("automatic_retry") is not False or not isinstance(frames, list)
                or len(frames) != len(intent["times"])):
            raise BridgeError("task_frame_capture_identity_mismatch")
        result = []
        for index, frame in enumerate(frames):
            if not _frame_valid(frame, index, intent["times"][index], intent["duration_seconds"]):
                raise BridgeError("task_frame_capture_invalid")
            path = self._safe(directory / "capture" / frame["path"])
            try:
                raw = path.read_bytes()
                if len(raw) > 20_000_000 or len(raw) != frame["bytes"] or _hash(raw) != frame["sha256"]:
                    raise BridgeError("task_frame_image_changed")
                with Image.open(io.BytesIO(raw)) as image:
                    if image.format != "JPEG" or image.size != (frame["width"], frame["height"]):
                        raise BridgeError("task_frame_image_invalid")
                    image.load()
            except (OSError, UnidentifiedImageError, SyntaxError, ValueError) as exc:
                if isinstance(exc, BridgeError):
                    raise
                raise BridgeError("task_frame_image_invalid") from None
            result.append({**copy.deepcopy(frame), "image_format": "JPEG", "image_bytes": raw})
        return result

    @staticmethod
    def _metadata(frame):
        return {"frame_id": frame["id"], "requested_seconds": frame["requested_seconds"],
                "time_seconds": frame["actual_frame_pts_seconds"], "sha256": frame["sha256"],
                "bytes": frame["bytes"], "width": frame["width"], "height": frame["height"],
                "image_format": "JPEG"}

    def _projection(self, answer, frames, source):
        from vision_pipeline import parse_reply
        if (not isinstance(answer, dict) or answer.get("transport_state", "received") != "received"
                or answer.get("finish_reason") not in (None, "stop")):
            raise BridgeError("task_frame_reply_invalid")
        parsed = parse_reply(answer.get("text"), frames)
        if len(parsed["limits"]) > 32 or any(len(line) > 6000 for line in parsed["limits"]):
            raise BridgeError("task_frame_reply_invalid")
        by_id = {item["frame_id"]: item for item in parsed["frames"]}
        observations = [{"frame_id": frame["id"], "time_seconds": frame["actual_frame_pts_seconds"],
            "frame_sha256": frame["sha256"], "role": "untrusted_model_frame_observation",
            "quality_approved": False, **{key: by_id[frame["id"]][key]
                for key in ("visible_text", "observations", "uncertain")}} for frame in frames]
        return {"state": "available", "source": copy.deepcopy(source),
            "observations": observations, "frames": [self._metadata(frame) for frame in frames],
            "limits": parsed["limits"] + ["离散选帧不能证明帧间过程；模型观察尚未核实。"],
            "quality_approved": False, "role": "untrusted_model_frame_observation"}

    def _failure(self, attempt, *, reused):
        return {"state": attempt["state"], "error_code": attempt.get("error_code", "task_frame_previous_attempt_unconfirmed"),
                "stage": attempt.get("stage"), "network_dispatched": attempt.get("network_dispatched", False),
                "received": attempt.get("received", False), "automatic_retry": False, "reused": reused,
                "limits": ["本次画面工具未取得可发布观察；此状态不能解释为视频没有相关画面。"]}

    def inspect(self, identity: str, material: dict, *, times: list[float], question: str) -> dict:
        with self._lock:
            directory = self._directory(identity)
            binding = self._binding(identity)
            missing = [key for key in _PERMISSIONS if binding.get(key) is not True]
            if missing:
                return {"state": "permission_missing", "missing_permissions": missing,
                        "error_code": "task_frame_permission_missing", "reused": False,
                        "network_dispatched": False, "received": False}
            self._checkpoint(identity, material=material)
            intent = self._intent(identity, binding, material, times, question)
            if directory.exists():
                stored = _read(self._safe(directory / _INTENT))
                if stored != intent:
                    raise BridgeError("task_frame_request_conflict")
                if (directory / _RESULT).exists():
                    self.validate(identity)
                    result = _read(directory / _RESULT)
                    return {**result["projection"], "manifest_sha256": _saved_hash(directory / _RESULT), "reused": True}
                attempt = _read(self._safe(directory / _ATTEMPT))
                self._checkpoint(identity, expected=stored)
                if attempt.get("intent_sha256") != _saved_hash(directory / _INTENT):
                    raise BridgeError("task_frame_saved_result_changed")
                if attempt.get("state") not in _TERMINAL:
                    attempt = {**attempt, "state": "outcome_unknown"}
                return self._failure(attempt, reused=True)
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                directory.mkdir(exist_ok=False)
            except FileExistsError:
                raise BridgeError("task_frame_previous_attempt_unconfirmed") from None
            with (directory / _INTENT).open("x", encoding="utf-8") as stream:
                json.dump(intent, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
            intent_hash = _saved_hash(directory / _INTENT)
            started = time.monotonic()
            attempt = {"state": "prepared", "stage": "capture", "intent_sha256": intent_hash,
                "model": MODEL, "automatic_retry": False, "calls": 0,
                "network_dispatched": False, "received": False}
            def save_attempt():
                atomic(self._safe(directory / _ATTEMPT), {**attempt, "elapsed_seconds": time.monotonic() - started})
            def checkpoint():
                self._safe(directory)
                self._checkpoint(identity, material=material, expected=intent)
            save_attempt()
            try:
                checkpoint()
                proof = self.capture(copy.deepcopy(material), list(intent["times"]), directory / "capture", checkpoint=checkpoint)
                checkpoint()
                frames = self._frames(directory, proof, intent)
                atomic(directory / _PROOF, proof)
            except Exception as exc:  # noqa: BLE001 -- classify capture failure without retrying external work
                checkpoint()
                attempt.update(state="not_dispatched", stage="capture", error_code=(
                    str(exc) if isinstance(exc, (BridgeError, FrameCaptureError)) else "task_frame_capture_failed_or_unknown"))
                save_attempt()
                return self._failure(attempt, reused=False)
            from vision_pipeline import PROMPT
            prompt = PROMPT + "\n请针对问题观察以下指定时点，只保留直接可见信息。问题与时点：" + json.dumps(
                {"question": question, "frames": [self._metadata(frame) for frame in frames]}, ensure_ascii=False)
            atomic(directory / _REQUEST, {"prompt": prompt, "intent_sha256": intent_hash,
                "model": MODEL, "frames": [self._metadata(frame) for frame in frames]})
            attempt.update(state="prepared", stage="vision")
            save_attempt()
            answer = None
            try:
                checkpoint()
                attempt.update(state="dispatching", calls=1, network_dispatched=True)
                save_attempt()
                # Fixed bytes are validated above; the mature adapter never reopens a path.
                answer = self.transport(prompt, [{k: v for k, v in frame.items() if k != "path"} for frame in frames])
                attempt.update(received=True, usage=_usage(answer.get("usage")) if isinstance(answer, dict) else None)
                atomic(directory / _REPLY, answer)
                checkpoint()
                projection = self._projection(answer, frames, intent["source"])
                self._frames(directory, proof, intent)
                checkpoint()
            except Exception as exc:  # noqa: BLE001 -- preserve ambiguous dispatch outcome without replay
                if isinstance(exc, RegionTransportError):
                    attempt.update(network_dispatched=exc.network_dispatched, received=exc.received,
                                   calls=int(exc.network_dispatched))
                attempt.update(state=("received_invalid" if attempt["received"] else "outcome_unknown"
                    if attempt["network_dispatched"] else "not_dispatched"),
                    error_code="task_frame_visual_reply_invalid" if attempt["received"] else
                        "task_frame_visual_outcome_unknown" if attempt["network_dispatched"] else "task_frame_visual_not_dispatched")
                if isinstance(answer, dict) and answer.get("transport_state") == "rejected":
                    attempt["state"] = "rejected"
                save_attempt()
                checkpoint()
                return self._failure(attempt, reused=False)
            attempt.update(state="available", stage="closed", received=True)
            save_attempt()
            references = {name: _saved_hash(self._safe(directory / name))
                          for name in (_INTENT, _ATTEMPT, _PROOF, _REQUEST, _REPLY)}
            checkpoint()
            atomic(directory / _RESULT, {"schema_version": 1, "intent": intent,
                "references": references, "projection": projection, "automatic_retry": False})
            try:
                checkpoint()
                self.validate(identity)
            except Exception:
                (directory / _RESULT).unlink(missing_ok=True)
                raise
            result_hash = _saved_hash(directory / _RESULT)
            self._known[identity] = result_hash
            return {**projection, "manifest_sha256": result_hash, "reused": False}

    def validate(self, identity) -> None:
        with self._lock:
            directory = self._directory(identity)
            path = self._safe(directory / _RESULT)
            result = _read(path)
            intent = _read(self._safe(directory / _INTENT))
            binding, current = self._checkpoint(identity, expected=intent)
            if self._intent(identity, binding, current, intent.get("times"), intent.get("question")) != intent:
                raise BridgeError("task_frame_saved_result_invalid")
            if (result.get("schema_version") != 1 or result.get("intent") != intent
                    or result.get("automatic_retry") is not False
                    or (identity in self._known and _saved_hash(path) != self._known[identity])):
                raise BridgeError("task_frame_saved_result_changed")
            expected_refs = {_INTENT, _ATTEMPT, _PROOF, _REQUEST, _REPLY}
            references = result.get("references")
            if not isinstance(references, dict) or set(references) != expected_refs:
                raise BridgeError("task_frame_saved_result_invalid")
            for filename, expected_hash in references.items():
                if _saved_hash(self._safe(directory / filename)) != expected_hash:
                    raise BridgeError("task_frame_saved_result_changed")
            attempt = _read(directory / _ATTEMPT)
            if (attempt.get("state") != "available" or attempt.get("received") is not True
                    or attempt.get("intent_sha256") != references[_INTENT]):
                raise BridgeError("task_frame_saved_result_invalid")
            proof = _read(directory / _PROOF)
            frames = self._frames(directory, proof, intent)
            # Existing transport retains both a <=2 MB body in base64 and its
            # parsed text; their JSON representation can exceed 4 MB.
            if self._projection(_read(directory / _REPLY, limit=6_000_000), frames, intent["source"]) != result.get("projection"):
                raise BridgeError("task_frame_saved_result_changed")
            self._checkpoint(identity, expected=intent)

    def asset(self, identity, frame_id) -> bytes:
        """Return an owned, registered JPEG after checking current fences and hashes."""
        with self._lock:
            self.validate(identity)
            directory = self._directory(identity)
            intent = _read(directory / _INTENT)
            frames = self._frames(directory, _read(directory / _PROOF), intent)
            matches = [frame for frame in frames if frame["id"] == frame_id]
            if len(matches) != 1:
                raise BridgeError("task_frame_asset_not_found")
            raw = matches[0]["image_bytes"]
            self._checkpoint(identity, expected=intent)
            return raw

    def metrics(self, identity) -> dict:
        """Read bounded visual-call diagnostics without dispatching or changing state."""
        with self._lock:
            directory = self._directory(identity)
            binding = self._binding(identity)
            row = self.ledger.get(identity)
            if (row.get("request_id") != identity or row.get("owner") != binding["owner"]
                    or row.get("master_id") != binding["source_id"]
                    or row.get("master_sha256") != binding["source_sha256"]):
                raise BridgeError("task_frame_identity_changed")
            attempt = _read(self._safe(directory / _ATTEMPT))
            state = attempt.get("state")
            if state == "available":
                self.validate(identity)
                usage = _usage(_read(self._safe(directory / _REPLY), limit=6_000_000).get("usage"))
            else:
                # A failed or interrupted operation is not replayed to recover
                # diagnostics. In particular, an unknown outcome reads no reply.
                usage = _usage(attempt.get("usage")) if attempt.get("received") is True else None
            elapsed = attempt.get("elapsed_seconds")
            calls, dispatched, received = (attempt.get(key) for key in ("calls", "network_dispatched", "received"))
            if (state not in _TERMINAL | {"prepared", "dispatching", "available"}
                    or attempt.get("model") != MODEL
                    or not isinstance(attempt.get("intent_sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", attempt["intent_sha256"])
                    or type(calls) is not int or calls not in (0, 1)
                    or type(dispatched) is not bool or type(received) is not bool
                    or calls != int(dispatched) or (received and not dispatched)
                    or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0):
                raise BridgeError("task_frame_metrics_invalid")
            return {"provider": "zhipu", "model": MODEL, "calls": calls,
                    "network_dispatched": dispatched, "received": received,
                    "elapsed_seconds": elapsed, "usage": usage}
