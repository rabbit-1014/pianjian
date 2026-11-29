import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "app"))
from video_action_agent import siliconflow_transcriber as speech


class TranscriptionResumeTest(unittest.TestCase):
    def test_retry_same_audio_only_submits_windows_without_a_result(self):
        with tempfile.TemporaryDirectory(prefix="speech-test-") as directory:
            root = Path(directory)
            first = root / "first.m4a"
            retry = root / "retry.m4a"
            first.write_bytes(b"same confirmed audio")
            retry.write_bytes(first.read_bytes())
            first_window = b"\1\0" * speech.SAMPLE_RATE
            second_window = b"\2\0" * speech.SAMPLE_RATE

            def decode(source, output, duration, checkpoint):
                with wave.open(str(output), "wb") as writer:
                    writer.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", "not compressed"))
                    writer.writeframes(first_window + second_window)

            with (patch.object(speech, "_decode", decode),
                  patch.object(speech, "local_audio_path", side_effect=lambda path, limit: Path(path)),
                  patch("runtime_paths.data_dir", return_value=root),
                  patch.dict(speech.profile.PARAMETERS, {"chunk_seconds": 1}),
                  patch.object(speech, "CHUNK_RETRY_DELAYS", (0., 0.)),
                  patch.object(speech.httpx, "Client"),
                  patch.object(speech, "_request_text", side_effect=[
                      "第一段。", speech._TransientChunkError("transcription_timeout"),
                      speech._TransientChunkError("transcription_timeout"),
                      speech._TransientChunkError("transcription_timeout"), "第二段。",
                  ]) as send):
                with self.assertRaises(speech.TranscriptionError) as failure:
                    speech.transcribe_siliconflow(first, api_key="test-key")
                self.assertEqual(failure.exception.code, "transcription_timeout")
                result = speech.transcribe_siliconflow(retry, api_key="test-key")
            self.assertEqual([entry.args[1] for entry in send.call_args_list],
                             [first_window, second_window, second_window, second_window, second_window])
            self.assertEqual([segment["text"] for segment in result["segments"]],
                             ["第一段。", "第二段。"])
            self.assertEqual(result["chunk_coverage"]["chunk_count"], 2)


if __name__ == "__main__":
    unittest.main()
