from pathlib import Path
from runtime_paths import data_dir
PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
def _writable(*parts):
    path = data_dir().joinpath('bilinote', *parts)
    path.mkdir(parents=True, exist_ok=True)
    return str(path)
def get_data_dir():
    return _writable('data')
def get_model_dir(subdir='whisper'):
    return _writable('models', subdir)
def get_app_dir(subdir=''):
    return _writable('data', subdir)
