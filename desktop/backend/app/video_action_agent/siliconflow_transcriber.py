"""Transcribe bounded audio windows through the configured SiliconFlow account."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from bridge_contract import atomic
import runtime_paths
from runtime_paths import ffmpeg_executable
from . import siliconflow_profile as profile
from .local_transcriber import TranscriptionError, audio_hash, local_audio_path, validate_result

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
HTTP_ERRORS = {
    401: "speech_auth_failed",
    402: "speech_balance_insufficient",
    403: "speech_auth_failed",
    429: "speech_rate_limited",
}
CHUNK_RETRY_DELAYS = (0.5, 1.0)
TRANSIENT_HTTP_STATUS = {408, 500, 502, 503, 504}


class _TransientChunkError(TranscriptionError):
    """A known transient request failure, not an auth/quota or payload rejection."""


def _endpoint(relay_endpoint, api_key):
    if relay_endpoint is None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise TranscriptionError("speech_key_missing")
        return profile.ENDPOINT, {"Authorization": f"Bearer {api_key}"}
    try:
        if not isinstance(relay_endpoint, str) or any(c.isspace() for c in relay_endpoint):
            raise ValueError()
        url = urlsplit(relay_endpoint)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or not url.path.startswith("/")
                or url.port not in {None, 443}):
            raise ValueError()
    except ValueError:
        raise TranscriptionError("speech_service_unavailable") from None
    return relay_endpoint, {}


def _decode(source, destination, max_duration, checkpoint):
    decoder = ffmpeg_executable()
    if not decoder.is_file():
        raise TranscriptionError("local_runtime_unavailable")
    command = [
        str(decoder), "-nostdin", "-v", "error", "-i", str(source),
        "-map", "0:a:0", "-t", str(max_duration + 1), "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-c:a", "pcm_s16le", str(destination),
    ]
    try:
        with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child:
            try:
                while child.poll() is None:
                    checkpoint()
                    try:
                        child.wait(timeout=0.25)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.kill()
            if child.returncode:
                raise TranscriptionError("decode_failed")
    except OSError:
        raise TranscriptionError("decode_failed") from None


def _request_text(client, frames, remaining, *, endpoint=profile.ENDPOINT):
    with io.BytesIO() as payload:
        with wave.open(payload, "wb") as container:
            container.setparams((1, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
            container.writeframes(frames)
        try:
            response = client.post(
                endpoint, data={"model": profile.MODEL_ID},
                files={"file": ("audio.wav", payload.getvalue(), "audio/wav")},
                timeout=httpx.Timeout(min(45.0, remaining), connect=min(10.0, remaining)),
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise _TransientChunkError("transcription_timeout") from None
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            raise _TransientChunkError("speech_service_unavailable") from None
        except httpx.RequestError:
            raise TranscriptionError("speech_service_unavailable") from None
    if not response.is_success:
        if response.status_code in TRANSIENT_HTTP_STATUS:
            raise _TransientChunkError("speech_service_unavailable")
        raise TranscriptionError(HTTP_ERRORS.get(response.status_code, "speech_service_unavailable"))
    try:
        text = response.json()["text"]
        if not isinstance(text, str) or len(text) > 65536:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise TranscriptionError("speech_service_unavailable") from None
    return re.sub(r"<\|[^|]*\|>", "", text).strip()


def _request_chunk(client, frames, checkpoint, endpoint):
    for attempt in range(len(CHUNK_RETRY_DELAYS) + 1):
        try:
            return _request_text(client, frames, checkpoint(), endpoint=endpoint)
        except _TransientChunkError:
            # The original global deadline and cancellation fence apply to all
            # attempts, including backoff. Never repeat a completed window.
            checkpoint()
            if attempt == len(CHUNK_RETRY_DELAYS):
                raise
            until = time.monotonic() + CHUNK_RETRY_DELAYS[attempt]
            while (delay := until - time.monotonic()) > 0:
                time.sleep(min(delay, 0.1, checkpoint()))


def _read_progress(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def transcribe_siliconflow(
    audio_path: str | Path, *, api_key: str, timeout_seconds: float = 900,
    max_duration: float = 7200, max_bytes: int = 512 * 1024 * 1024,
    cancel_check=None, on_poll=None, relay_endpoint: str | None = None,
) -> dict:
    endpoint, headers = _endpoint(relay_endpoint, api_key)
    deadline = time.monotonic() + timeout_seconds

    def checkpoint():
        if on_poll is not None:
            on_poll()
        if cancel_check is not None and cancel_check():
            raise TranscriptionError("transcription_cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TranscriptionError("transcription_timeout")
        return remaining

    checkpoint()
    source = local_audio_path(audio_path, max_bytes)
    source_hash = audio_hash(source)
    pcm_digest = hashlib.sha256()
    segments, manifest = [], []
    window_samples = SAMPLE_RATE * profile.PARAMETERS["chunk_seconds"]
    resume_key = hashlib.sha256(
        f"{endpoint}|{profile.MODEL_ID}|{profile.INPUT_ENCODING}|{window_samples}|{source_hash}".encode()
    ).hexdigest()
    progress_path = runtime_paths.data_dir() / "recognition" / "siliconflow-progress" / (resume_key + ".json")
    progress = _read_progress(progress_path)
    with tempfile.TemporaryDirectory(prefix=".speech-", dir=source.parent) as directory:
        decoded = Path(directory) / "audio.wav"
        _decode(source, decoded, max_duration, checkpoint)
        try:
            reader = wave.open(str(decoded), "rb")
        except (wave.Error, EOFError, OSError):
            raise TranscriptionError("decode_failed") from None
        with reader, httpx.Client(headers=headers) as client:
            total = reader.getnframes()
            duration = total / SAMPLE_RATE
            if (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) != (
                SAMPLE_RATE, 1, SAMPLE_WIDTH,
            ):
                raise TranscriptionError("decode_failed")
            if not total:
                raise TranscriptionError("empty_audio")
            if duration > max_duration:
                raise TranscriptionError("duration_limit")
            for index, start in enumerate(range(0, total, window_samples)):
                checkpoint()
                end = min(start + window_samples, total)
                frames = reader.readframes(end - start)
                if len(frames) != (end - start) * SAMPLE_WIDTH:
                    raise TranscriptionError("decode_failed")
                pcm_digest.update(frames)
                frame_hash = hashlib.sha256(frames).hexdigest()
                cached = progress.get(str(index))
                if (isinstance(cached, dict) and cached.get("pcm_sha256") == frame_hash
                        and isinstance(cached.get("text"), str) and len(cached["text"]) <= 65536):
                    text = cached["text"]
                    asr_seconds = 0
                else:
                    started = time.monotonic()
                    text = _request_chunk(client, frames, checkpoint, endpoint)
                    checkpoint()
                    asr_seconds = time.monotonic() - started
                    progress[str(index)] = {"pcm_sha256": frame_hash, "text": text}
                    try:
                        progress_path.parent.mkdir(parents=True, exist_ok=True)
                        atomic(progress_path, progress)
                    except OSError:
                        pass  # Transcription can still complete when its resume file is unavailable.
                interval = {"start": start / SAMPLE_RATE, "end": end / SAMPLE_RATE}
                count = int(bool(text))
                if text:
                    segments.append({**interval, "text": text})
                manifest.append({
                    **interval, "index": index, "start_sample": start, "end_sample": end,
                    "asr_input_sha256": frame_hash,
                    "status": "speech_recognized" if count else "empty",
                    "segment_count": count, "asr_seconds": asr_seconds,
                })
    if audio_hash(source) != source_hash:
        raise TranscriptionError("input_changed")
    try:
        progress_path.unlink(missing_ok=True)
    except OSError:
        pass
    if not segments:
        raise TranscriptionError("no_speech_recognized")
    return validate_result({
        "kind": "audio_transcription", "audio_sha256": source_hash,
        "asr_input_sha256": pcm_digest.hexdigest(), "asr_input_encoding": profile.INPUT_ENCODING,
        "asr_input_hash_basis": profile.HASH_BASIS, "models": profile.MODELS,
        "software": profile.SOFTWARE, "parameters": profile.PARAMETERS,
        "timestamp_kind": profile.TIMESTAMP_KIND, "time_origin": "local_audio_first_decoded_sample",
        "automatically_verified_truth": False, "duration": duration, "segments": segments,
        "chunk_manifest": manifest, "chunk_coverage": {
            "kind": "all_input_samples_processed", "total_sample_count": total,
            "chunk_count": len(manifest), "empty_chunk_count": len(manifest) - len(segments),
        },
    }, source_hash, max_duration)
