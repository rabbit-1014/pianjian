"""Select an owned business library without moving data or touching DPAPI keys.

Call select_import only before business initialization; the host owns restart
and active-operation exclusion. No import, replay, service or network runs here.
"""
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
from uuid import UUID


_LOCK = threading.RLock()
_SELECTOR = 'library-selection.json'


class LibraryError(ValueError):
    """Stable nonsensitive error code for the desktop host."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _guard(path, *, required=False, directory=True):
    try:
        path = Path(path)
    except (TypeError, ValueError):
        raise LibraryError('invalid_library_path') from None
    if (not path.is_absolute() or '..' in path.parts
            or '\0' in str(path) or str(path).startswith(('\\\\', '//')) or path == Path(path.anchor)):
        raise LibraryError('invalid_library_path')
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            if required:
                raise LibraryError('library_missing') from None
            continue
        except OSError:
            raise LibraryError('library_unavailable') from None
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise LibraryError('linked_library')
        if (part != path or directory) and not stat.S_ISDIR(info.st_mode):
            raise LibraryError('invalid_library_path')
    return path


def _import_path(root, relative):
    if not isinstance(relative, str) or not relative.startswith('imports/'):
        raise LibraryError('invalid_library_selection')
    identity = relative[len('imports/'):]
    try:
        if str(UUID(identity)) != identity:
            raise ValueError()
    except (ValueError, AttributeError):
        raise LibraryError('invalid_library_selection') from None
    return _guard(root / 'imports' / identity, required=True)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError()
        value[key] = item
    return value


def selected_library(data_dir):
    """Return the selected existing import, safe legacy root, or default path.

    Read-only: an absent default library is returned without creating it.
    """
    root = _guard(data_dir)
    selector = _guard(root / _SELECTOR, directory=False)
    try:
        if selector.exists():
            info = selector.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096:
                raise LibraryError('invalid_library_selection')
            value = json.loads(selector.read_bytes(), object_pairs_hook=_object)
            if (not isinstance(value, dict) or set(value) != {'schema_version', 'library'}
                    or type(value['schema_version']) is not int or value['schema_version'] != 1):
                raise LibraryError('invalid_library_selection')
            _guard(selector, required=True, directory=False)
            return _import_path(root, value['library'])
        # An existing legacy layout wins only when no explicit selection exists.
        legacy = False
        for name in ('sources', 'outputs'):
            folder = _guard(root / name)
            legacy = folder.exists() or legacy
        return root if legacy else _guard(root / 'library')
    except (OSError, ValueError, TypeError, RecursionError) as error:
        if isinstance(error, LibraryError):
            raise
        raise LibraryError('invalid_library_selection') from None


def can_switch_import(data_dir):
    """False for saved records or unsafe selection/storage; empty trees are fine."""
    try:
        library = selected_library(data_dir)
        for relative in ('sources/.jobs', 'outputs/.purposes'):
            records = _guard(library / relative)
            if records.exists() and next(records.iterdir(), None) is not None:
                return False
        return True
    except (LibraryError, OSError):
        return False


def select_import(data_dir, imported_path):
    """Atomically select one direct imports/UUID directory; never copy or merge."""
    with _LOCK:
        root = _guard(data_dir, required=True)
        imported = _guard(imported_path, required=True)
        if imported.parent != root / 'imports':
            raise LibraryError('invalid_library_selection')
        target = _import_path(root, 'imports/' + imported.name)
        if not can_switch_import(root):
            raise LibraryError('library_not_empty_or_unsafe')
        selector = root / _SELECTOR
        temporary = None
        try:
            descriptor, filename = tempfile.mkstemp(prefix='.library-selection-', suffix='.tmp', dir=root)
            temporary = Path(filename)
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
                json.dump({'schema_version': 1, 'library': 'imports/' + target.name}, stream)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            _guard(target, required=True)
            _guard(selector, directory=False)
            os.replace(temporary, selector)
        except OSError:
            raise LibraryError('library_selection_write_failed') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return target
