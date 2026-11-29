"""Personal desktop model credential storage using current-user Windows DPAPI.

Only encrypted bytes are persisted. The host owns the supplied application
user-data directory and the settings UI; this module never reads environment
credentials or contacts a model/provider.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import tempfile
import threading


MODEL_NAME = 'deepseek-v4-pro'
_UI_FORBIDDEN = 0x1
_MAX_BLOB_BYTES = 65536


class SettingsError(Exception):
    """Stable, nonsensitive code suitable for the settings UI."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _DataBlob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]


def _valid_key(value):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= 4096
            and not any(char in value for char in ('\x00', '\r', '\n')))


def _crypt(data, *, decrypt):
    """Call DPAPI with no prompt and no CRYPTPROTECT_LOCAL_MACHINE flag."""
    code = 'model_key_unreadable' if decrypt else 'model_key_protection_failed'
    if os.name != 'nt':
        raise SettingsError(code)
    source_buffer = ctypes.create_string_buffer(data, len(data))
    source = _DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = _DataBlob()
    kernel = None
    try:
        crypt = ctypes.WinDLL('crypt32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        blob_pointer = ctypes.POINTER(_DataBlob)
        if decrypt:
            operation = crypt.CryptUnprotectData
            description_pointer = ctypes.POINTER(wintypes.LPWSTR)
        else:
            operation = crypt.CryptProtectData
            description_pointer = wintypes.LPCWSTR
        operation.argtypes = [blob_pointer, description_pointer, blob_pointer,
                              ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob_pointer]
        operation.restype = wintypes.BOOL
        if not operation(ctypes.byref(source), None, None, None, None,
                         _UI_FORBIDDEN, ctypes.byref(result)):
            raise SettingsError(code)
        if not result.pbData or not result.cbData or result.cbData > _MAX_BLOB_BYTES:
            raise SettingsError(code)
        return ctypes.string_at(result.pbData, result.cbData)
    except (OSError, ValueError, OverflowError):
        raise SettingsError(code) from None
    finally:
        ctypes.memset(source_buffer, 0, len(data))
        if result.pbData and kernel is not None:
            ctypes.memset(result.pbData, 0, result.cbData)
            kernel.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))


class ModelSettings:
    filename = 'model-key.dpapi'

    def __init__(self, data_dir):
        try:
            root = Path(data_dir)
            if not root.is_absolute() or root == Path(root.anchor):
                raise ValueError()
            self._root = root.resolve()
        except (OSError, TypeError, ValueError):
            raise SettingsError('data_directory_invalid') from None
        self._path = self._root / self.filename
        self._lock = threading.RLock()

    def configured(self):
        # Corruption is distinguishable from an absent credential, and never
        # causes a silent reset/deletion. The caller can offer reconfiguration.
        return bool(self.read_key())

    def read_key(self):
        with self._lock:
            try:
                if self._path.is_symlink():
                    raise SettingsError('model_key_unreadable')
                if self._path.stat().st_size > _MAX_BLOB_BYTES:
                    raise SettingsError('model_key_unreadable')
                blob = self._path.read_bytes()
            except FileNotFoundError:
                return ''
            except OSError:
                raise SettingsError('model_key_unreadable') from None
            if not blob or len(blob) > _MAX_BLOB_BYTES:
                raise SettingsError('model_key_unreadable')
            try:
                key = _crypt(blob, decrypt=True).decode('utf-8')
            except UnicodeError:
                raise SettingsError('model_key_unreadable') from None
            if not _valid_key(key):
                raise SettingsError('model_key_unreadable')
            return key

    def save_key(self, value):
        if not _valid_key(value):
            raise SettingsError('model_key_invalid')
        try:
            encoded = value.encode('utf-8')
        except UnicodeError:
            raise SettingsError('model_key_invalid') from None
        encrypted = _crypt(encoded, decrypt=False)
        with self._lock:
            temporary = None
            try:
                self._root.mkdir(parents=True, exist_ok=True)
                descriptor, temporary = tempfile.mkstemp(prefix='.model-key-', suffix='.tmp', dir=self._root)
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(encrypted)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self._path)
                temporary = None
            except OSError:
                raise SettingsError('model_key_save_failed') from None
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass


class SpeechSettings(ModelSettings):
    """Project provisioned, stored separately from the user's text-model key."""

    filename = 'siliconflow-key.dpapi'
