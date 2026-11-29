"""Bound file-tool adapter for pinned DeerFlow LocalSandbox.

Construct once in a dedicated execution process and register with native
set_sandbox_provider(). This enforces structured file-tool paths; it does not
isolate hostile host processes or concurrent OS-level filesystem mutation.
"""
import errno
import os
from pathlib import Path
import re
import threading

from deerflow.sandbox.local.local_sandbox import LocalSandbox, PathMapping
from deerflow.sandbox.local.local_sandbox_provider import LocalSandboxProvider


_PREFIX = '/mnt/user-data'
_FOLDERS = ('workspace', 'uploads', 'outputs')
_SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z')
_DEVICE = re.compile(r'(CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z', re.I)


def _denied():
    # Do not disclose internal host directories in the model-visible exception.
    return PermissionError(errno.EACCES, 'File access outside the authorized execution is denied')


class EmbeddedLocalSandbox(LocalSandbox):
    """Native file operations with a fail-closed virtual path resolver."""

    def __init__(self, sandbox_id, mappings):
        super().__init__(sandbox_id, path_mappings=mappings)
        self._pinned_roots = {m: os.path.realpath(m.local_path) for m in mappings}

    def _resolve_path_with_mapping(self, path):
        if not isinstance(path, str) or not path.startswith(_PREFIX + '/'):
            raise _denied()
        if '\\' in path or ':' in path or any(ord(c) < 32 for c in path):
            raise _denied()
        parts = path.rstrip('/').split('/')[1:]
        if any(p in ('', '.', '..') or p.endswith((' ', '.')) or _DEVICE.fullmatch(p)
               for p in parts):
            raise _denied()
        match = self._find_path_mapping(path)
        if match is None:
            raise _denied()
        mapping, _ = match
        # Native caches mount realpaths. Recheck the actual mount each time so
        # replacing an ancestor with a junction cannot redirect a cached root.
        if os.path.normcase(os.path.realpath(mapping.local_path)) != os.path.normcase(self._pinned_roots[mapping]):
            raise _denied()
        try:
            return super()._resolve_path_with_mapping(path)
        except PermissionError:
            raise _denied() from None

    def list_dir(self, path, max_depth=2):
        if path in (_PREFIX, _PREFIX + '/'):
            return sorted(f'{_PREFIX}/{folder}/' for folder in _FOLDERS)
        return super().list_dir(path, max_depth)

    def execute_command(self, *args, **kwargs):
        raise _denied()


class EmbeddedSandboxProvider(LocalSandboxProvider):
    """Immutable owner/thread provider; no unscoped local singleton fallback.

    app_data_root is mandatory operator-authorized local storage. The caller
    must align native Paths(base_dir=app_data_root), runtime user_id, thread_id,
    and thread_data outputs_path. No config-supplied arbitrary mounts are read.
    """

    # This provider enforces the empty skill policy by denying every skill
    # path and every command. The native middleware requires this capability
    # even for available_skills=set(). Nonempty projections fail closed below;
    # this declaration does not enable native shared skill mounts.
    supports_agent_skill_isolation = True

    def __init__(self, *, app_data_root, owner_id, thread_id):
        if any(not isinstance(value, str) or not _SAFE_ID.fullmatch(value)
               for value in (owner_id, thread_id)):
            raise ValueError('Invalid execution owner or thread identity')
        root = Path(app_data_root)
        if not root.is_absolute() or root == Path(root.anchor):
            raise ValueError('An explicit absolute application data directory is required')
        root.mkdir(parents=True, exist_ok=True)
        root = root.resolve()
        scope = root / 'users' / owner_id / 'threads' / thread_id / 'user-data'
        mappings = []
        for folder in _FOLDERS:
            directory = scope / folder
            # Reject pre-existing owner/thread/folder junction redirection,
            # including redirection to a different task within the app root.
            if os.path.normcase(str(directory.resolve())) != os.path.normcase(str(directory)):
                raise _denied()
            directory.mkdir(parents=True, exist_ok=True)
            mappings.append(PathMapping(f'{_PREFIX}/{folder}', str(directory)))
        self._owner_id = owner_id
        self._thread_id = thread_id
        # Native tools reserve local: for legacy host-path rewriting. This
        # custom provider resolves virtual paths itself, so use an opaque
        # provider ID to preserve the native custom-provider tool branch.
        self._sandbox_id = f'embedded:{owner_id}:{thread_id}'
        self._skill_projection_root = scope.parent / 'skills_view'
        self._sandbox = EmbeddedLocalSandbox(self._sandbox_id, mappings)
        self._closed = False
        self._lock = threading.Lock()

    def acquire(self, thread_id=None, *, user_id=None):
        with self._lock:
            if self._closed or thread_id != self._thread_id or user_id not in (None, self._owner_id):
                raise _denied()
            return self._sandbox_id

    def get(self, sandbox_id):
        with self._lock:
            return self._sandbox if not self._closed and sandbox_id == self._sandbox_id else None

    def sync_agent_skills(self, sandbox_id, *, thread_id, user_id, projection):
        """Accept only the bound native empty projection; never mount skills."""
        if (sandbox_id != self.acquire(thread_id, user_id=user_id)
                or user_id != self._owner_id):
            raise _denied()
        try:
            for category in ('public', 'custom', 'legacy', 'integrations'):
                path = Path(getattr(projection, category))
                expected = self._skill_projection_root / category
                if (os.path.normcase(str(path)) != os.path.normcase(str(expected))
                        or os.path.normcase(str(path.resolve(strict=True))) != os.path.normcase(str(expected))
                        or not path.is_dir() or any(path.iterdir())):
                    raise _denied()
        except (OSError, AttributeError, TypeError):
            raise _denied() from None

    def release(self, sandbox_id):
        # Match native local provider lifetime: release does not delete files.
        pass

    def reset(self):
        with self._lock:
            self._closed = True

    def shutdown(self):
        self.reset()
