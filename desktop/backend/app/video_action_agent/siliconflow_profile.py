"""The cloud service returns text for each submitted audio window."""

MODEL_ID = "FunAudioLLM/SenseVoiceSmall"
ENDPOINT = "https://api.siliconflow.cn/v1/audio/transcriptions"
MODELS = {"asr": {"id": MODEL_ID, "provider": "siliconflow"}}
SOFTWARE = {"siliconflow_api": "v1"}
PARAMETERS = {
    "chunk_seconds": 60,
    "chunk_strategy": "fixed_nonoverlapping_windows",
}
INPUT_ENCODING = "pcm_s16le_16000_mono"
HASH_BASIS = "actual_submitted_pcm"
TIMESTAMP_KIND = "fixed_audio_window"
