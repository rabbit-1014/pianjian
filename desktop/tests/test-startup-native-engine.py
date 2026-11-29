import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend' / 'app'))
import native_engine


def test_viewing_saved_material_does_not_load_the_generation_runtime(tmp_path, monkeypatch):
    imported = []
    def load(name):
        imported.append(name)
        raise AssertionError('generation stack imported on app startup')
    monkeypatch.setattr(native_engine, 'importlib', types.SimpleNamespace(import_module=load))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, 'app', types.ModuleType('app'))
    engine = native_engine.NativeEngine(tmp_path / 'native-engine')
    assert engine.output.is_dir()
    assert imported == []


def test_saving_native_notes_does_not_load_generator(tmp_path, monkeypatch):
    loads = []
    def load(name):
        loads.append(name)
        raise AssertionError('generation stack imported while saving a note')
    monkeypatch.setattr(native_engine, 'importlib', types.SimpleNamespace(import_module=load))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, 'app', types.ModuleType('app'))
    engine = native_engine.NativeEngine(tmp_path / 'native-engine')
    assert loads == []
    body = {'markdown':'fixture note', 'transcript':{}, 'audio_meta':{}}
    first = engine.save_amendment('first', body, engine.output)
    second = engine.save_amendment('second', body, engine.output)
    assert json.loads(first.read_text(encoding='utf-8')) == body
    assert json.loads(second.read_text(encoding='utf-8')) == body
    assert loads == []
    assert engine.native is None
    assert (engine.output / 'second_markdown.md').read_text(encoding='utf-8') == 'fixture note'
