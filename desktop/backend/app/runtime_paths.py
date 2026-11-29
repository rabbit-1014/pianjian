"""Application resources are read-only; all personal state belongs to userData."""
import os
from pathlib import Path
import sys

APP_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = Path(os.environ.get('VAA_RESOURCE_DIR', APP_DIR.parents[1])).resolve()

def data_dir():
    configured = os.environ.get('VAA_DATA_DIR')
    if configured:
        return Path(configured).resolve()
    base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local'))
    return base / 'VideoActionAgent' / 'backend'

def resource(*parts):
    return RESOURCE_DIR.joinpath(*parts)

def python_executable():
    return Path(os.environ.get('VAA_PYTHON_EXECUTABLE', sys.executable)).resolve()

def media_python_executable():
    return Path(os.environ.get('VAA_MEDIA_PYTHON_EXECUTABLE', resource('media','python','python.exe'))).resolve()

def worker_script(name):
    return APP_DIR / 'scripts' / name

def ffmpeg_executable():
    return Path(os.environ.get('VAA_FFMPEG', resource('ffmpeg', 'ffmpeg.exe'))).resolve()

def onnx_models():
    return Path(os.environ.get('VAA_ONNX_MODELS', resource('models', 'onnx'))).resolve()

def legacy_models():
    return Path(os.environ.get('VAA_LEGACY_MODELS', resource('models', 'legacy'))).resolve()
