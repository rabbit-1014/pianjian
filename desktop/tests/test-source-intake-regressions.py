"""Offline fault injection for cloud ASR, shared links, and audio lifetimes."""

import hashlib
import sys
import wave
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "app"))
from cached_capture import VerifiedCacheCapture
from video_action_agent import content_intake as intake, siliconflow_transcriber as speech
from video_action_agent.local_flow import FlowError, LocalFlow
from video_action_agent.source_access import SourceAccessError, VideoRef
from video_action_agent.source_candidate_bundle import build_bundle, read_bundle


BVID = "BV1AJen6SEVQ"
SOURCE = f"https://www.bilibili.com/video/{BVID}/?p=42"
WINDOW = b"\1\0" * speech.SAMPLE_RATE
PROOF = {"bvid": BVID, "page": 42, "cid": 41961066345, "part_title": "part42",
         "collection_title": "test", "duration_seconds": 1., "stream_duration_seconds": 1.,
         "observed_at": "2026-11-25T00:00:00Z", "access_mode": "anonymous_public_client",
         "identity_evidence": "view.pages + exact page_index/cid request + CDN path CID",
         "browser_session_ref": None}
AUDIO = b"synthetic audio fixture"


def client_fixture(monkeypatch, handler):
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real_client(
        *a, **kw, transport=httpx.MockTransport(handler)))


def setup_asr(monkeypatch, tmp_path, handler):
    def decode(source, output, duration, checkpoint):
        with wave.open(str(output), "wb") as writer:
            writer.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", "not compressed"))
            writer.writeframes(WINDOW)

    monkeypatch.setattr(speech, "_decode", decode)
    monkeypatch.setattr(speech.runtime_paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(speech, "CHUNK_RETRY_DELAYS", (0., 0.), raising=False)
    client_fixture(monkeypatch, handler)
    audio = tmp_path / "fixture.m4a"
    audio.write_bytes(AUDIO)
    return audio


@pytest.mark.parametrize("failure", ["timeout", 503])
def test_asr_transient_failure_recovers_current_window(monkeypatch, tmp_path, failure):
    attempts = []

    def handler(request):
        attempts.append(request)
        if len(attempts) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("offline fixture")
            return httpx.Response(failure)
        return httpx.Response(200, json={"text": "fixture"})

    result = speech.transcribe_siliconflow(setup_asr(monkeypatch, tmp_path, handler), api_key="test-only")
    assert len(attempts) == 2
    assert result["segments"] == [{"start": 0., "end": 1., "text": "fixture"}]


@pytest.mark.parametrize("status, code", [(401, "speech_auth_failed"), (402, "speech_balance_insufficient"),
    (403, "speech_auth_failed"), (429, "speech_rate_limited"), (400, "speech_service_unavailable")])
def test_asr_does_not_retry_nontransient_rejection(monkeypatch, tmp_path, status, code):
    attempts = []

    def handler(request):
        attempts.append(request)
        return httpx.Response(status)

    audio = setup_asr(monkeypatch, tmp_path, handler)
    with pytest.raises(speech.TranscriptionError, match=code):
        speech.transcribe_siliconflow(audio, api_key="test-only")
    assert len(attempts) == 1


def test_asr_stops_at_retry_limit(monkeypatch, tmp_path):
    attempts = []

    def handler(request):
        attempts.append(request)
        raise httpx.ReadTimeout("offline fixture")

    audio = setup_asr(monkeypatch, tmp_path, handler)
    with pytest.raises(speech.TranscriptionError, match="transcription_timeout"):
        speech.transcribe_siliconflow(audio, api_key="test-only")
    assert len(attempts) == 3


def test_asr_cancel_does_not_try_another_window(monkeypatch, tmp_path):
    attempts = []

    def handler(request):
        attempts.append(request)
        raise httpx.ConnectError("offline fixture")

    audio = setup_asr(monkeypatch, tmp_path, handler)
    with pytest.raises(speech.TranscriptionError, match="transcription_cancelled"):
        speech.transcribe_siliconflow(audio, api_key="test-only", cancel_check=lambda: bool(attempts))
    assert len(attempts) == 1


def test_asr_deadline_prevents_retry(monkeypatch, tmp_path):
    attempts = []
    clock = [0.]

    def handler(request):
        attempts.append(request)
        clock[0] = 5.
        raise httpx.ReadTimeout("offline fixture")

    audio = setup_asr(monkeypatch, tmp_path, handler)
    monkeypatch.setattr(speech.time, "monotonic", lambda: clock[0])
    with pytest.raises(speech.TranscriptionError, match="transcription_timeout"):
        speech.transcribe_siliconflow(audio, api_key="test-only", timeout_seconds=4.)
    assert len(attempts) == 1


@pytest.mark.parametrize("endpoint, key", [(None, "test-only"), ("https://relay.example.test/asr", "")])
def test_asr_direct_and_relay_auth_boundaries(monkeypatch, tmp_path, endpoint, key):
    def handler(request):
        assert str(request.url) == (endpoint or speech.profile.ENDPOINT)
        assert request.headers.get("authorization") == (f"Bearer {key}" if endpoint is None else None)
        return httpx.Response(200, json={"text": "fixture"})

    audio = setup_asr(monkeypatch, tmp_path, handler)
    result = speech.transcribe_siliconflow(audio, api_key=key, relay_endpoint=endpoint)
    assert result["segments"][0]["text"] == "fixture"


def test_asr_missing_direct_key_and_invalid_relay_never_submit(monkeypatch, tmp_path):
    audio = setup_asr(monkeypatch, tmp_path, lambda req: pytest.fail("unexpected network"))
    with pytest.raises(speech.TranscriptionError):
        speech.transcribe_siliconflow(audio, api_key="", relay_endpoint=None)
    with pytest.raises(speech.TranscriptionError):
        speech.transcribe_siliconflow(audio, api_key="", relay_endpoint="http://relay.example.test/asr")


def flow(source):
    return LocalFlow._request(str(uuid4()), source, "learn", allow_local_audio_read=True, allow_model_text=True)


def test_shared_normal_url_is_canonicalized_without_network(monkeypatch):
    client_fixture(monkeypatch, lambda req: pytest.fail("normal URL must stay offline"))
    request, ref = flow(f"【视频标题】 {SOURCE}&share_source=copy 「哔哩哔哩」")
    assert ref == VideoRef(BVID, 42)
    assert request["source"] == SOURCE
    assert VideoRef.parse(request["source"]) == ref


@pytest.mark.parametrize("short_p, destination", [("", SOURCE), ("?p=42", SOURCE.split("?")[0])])
def test_short_link_resolves_share_and_preserves_page(monkeypatch, short_p, destination):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.host == "b23.tv"
        return httpx.Response(302, headers={"Location": destination})

    client_fixture(monkeypatch, handler)
    request, ref = flow(f"【视频标题】https://b23.tv/Fixture{short_p} 复制链接打开B站")
    assert ref == VideoRef(BVID, 42)
    assert request["source"] == SOURCE
    assert flow(request["source"])[1] == ref
    assert VideoRef.parse(request["source"]) == ref
    assert len(calls) == 1


@pytest.mark.parametrize("url", ["https://b23.tv.example.test/Fixture", "https://name@b23.tv/Fixture",
    "https://127.0.0.1/video/" + BVID, f"{SOURCE} https://www.bilibili.com/video/BV1gD421u75J"])
def test_source_rejects_unsupported_or_ambiguous_share_offline(monkeypatch, url):
    client_fixture(monkeypatch, lambda req: pytest.fail("unsupported URL never submitted"))
    with pytest.raises(FlowError, match="invalid_flow_request"):
        flow(url)


@pytest.mark.parametrize("target", ["https://unrelated.example.test/video/" + BVID,
    "https://name@www.bilibili.com/video/" + BVID, SOURCE.replace("42", "41")])
def test_short_redirect_rejects_other_scope_and_conflicting_page(monkeypatch, target):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": target})

    client_fixture(monkeypatch, handler)
    with pytest.raises(FlowError, match="invalid_flow_request"):
        flow("https://b23.tv/Fixture?p=42")
    assert len(calls) == 1


def setup_intake(monkeypatch, tmp_path):
    audio = setup_asr(monkeypatch, tmp_path, lambda req: httpx.Response(200, json={"text": "fixture"}))
    result = speech.transcribe_siliconflow(audio, api_key="test-only")
    destinations = []

    class Session:
        def __init__(self, ref, **kwargs):
            assert ref == VideoRef(BVID, 42)

        def resolve(self):
            return PROOF.copy()

        def download(self, path):
            destinations.append(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(AUDIO)
            return {**PROOF, "local_path": str(path), "audio_sha256": hashlib.sha256(AUDIO).hexdigest(),
                    "audio_bytes": len(AUDIO), "downloaded_at": PROOF["observed_at"]}

        def close(self):
            pass

    root = tmp_path / "intake"
    monkeypatch.setattr(intake, "INTAKE_ROOT", root)
    monkeypatch.setattr(intake, "AudioSession", Session)
    return result, destinations, Session


@pytest.mark.parametrize("failure_stage", [None, "transcribing", "saving"])
def test_intake_removes_owned_audio_after_success_or_failure(monkeypatch, tmp_path, failure_stage):
    result, destinations, _ = setup_intake(monkeypatch, tmp_path)
    old_audio = intake.INTAKE_ROOT / "older" / "audio.m4a"
    old_audio.parent.mkdir(parents=True)
    old_audio.write_bytes(b"previous user media")
    output = tmp_path / "source"

    def stage(value):
        if value == failure_stage:
            raise intake.IntakeError("cancelled")

    kwargs = dict(allow_local_audio_read=True, on_stage=stage, transcriber=lambda *a, **kw: result)
    if failure_stage is None:
        intake.capture(SOURCE, output, **kwargs)
        assert read_bundle(output)["source_envelope"]["transcription"] == result
    else:
        with pytest.raises(intake.IntakeError, match="cancelled"):
            intake.capture(SOURCE, output, **kwargs)
    assert len(destinations) == 1
    assert not destinations[0].exists()
    assert not destinations[0].parent.exists()
    assert old_audio.read_bytes() == b"previous user media"


@pytest.mark.parametrize("equal", [True, False])
def test_verified_cache_keeps_proof_not_raw_audio(monkeypatch, tmp_path, equal):
    result, destinations, Session = setup_intake(monkeypatch, tmp_path)
    bundle = build_bundle({"schema_version": 1, "source_evidence": PROOF, "transcription": result},
                          VideoRef(BVID, 42), "live_anonymous_audio", tmp_path / "fixture.m4a")
    if not equal:
        bundle["source_envelope"]["transcription"]["audio_sha256"] = "0" * 64
    output = tmp_path / "new-source"
    fallback_calls = []

    def fallback(*a, **kw):
        fallback_calls.append(a)
        assert not destinations[0].exists()

    capture = VerifiedCacheCapture(tmp_path / "cache", bundle_supplier=lambda ref: [bundle],
                                   session_factory=Session, fallback=fallback)
    capture(SOURCE, output, allow_local_audio_read=True)
    assert (tmp_path / "cache" / output.name / "attempt.json").is_file()
    assert len(destinations) == 1
    assert not destinations[0].exists()
    if equal:
        assert read_bundle(output)["source_envelope"]["transcription"] == result
        assert (output / "current-audio-reuse-proof.json").is_file()
        assert not fallback_calls
    else:
        assert fallback_calls
