"""Explicit local opt-in. Operator receipts attest observations; parsing is not proof.

Schema 1 keeps the legacy two-hour receipt. Schema 2 binds an accepted deployment
to fresh, trusted, zero-model operator observations; it has no automatic startup.

No services are started. ``now`` accepts an aware datetime or a clock callable;
production callers should omit it so every readiness check uses current UTC time.
Configuration and receipt files are privileged operator inputs, never model output.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
from datetime import datetime, timedelta, timezone
from threading import Lock
from types import MappingProxyType
from urllib.parse import urlsplit

try:
    from .deerflow_client import DeerFlowClient
    from .platform_executor import PlatformExecutor
except ImportError:
    from deerflow_client import DeerFlowClient
    from platform_executor import PlatformExecutor


class PlatformRuntimeError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


_CONFIG_FIELDS = frozenset(('schema_version', 'base_url', 'owner_id', 'model_name',
    'policy_sha256', 'release_commit', 'internal_token_env', 'readiness_receipt', 'readiness_sha256'))
_RECEIPT_FIELDS = frozenset(('schema_version', 'status', 'owner_id', 'model_name',
    'policy_sha256', 'release_commit', 'deployment_id', 'host_key_fingerprint',
    'verified_at', 'valid_until', 'checks'))
_CHECKS = frozenset(('ready_endpoint', 'owner_routes', 'tool_allowlist', 'sandbox_isolation'))
_RELEASE = '345f08be00c8a9495079b732a39b46aa9af1584e'


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _read(path):
    # Bound parsing and reject duplicate fields rather than silently overriding.
    with Path(path).open('rb') as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError
    return data


def _json(data, fields, version=1):
    value = json.loads(data, object_pairs_hook=_pairs)
    if type(value) is not dict or set(value) != fields or type(value['schema_version']) is not int or value['schema_version'] != version:
        raise ValueError
    return value


def _text(value, limit=256):
    if not isinstance(value, str) or not value.strip() or len(value.encode('utf-8')) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError
    return value


def _timestamp(value):
    parsed = datetime.fromisoformat(_text(value))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError
    return parsed


def _clock(now):
    value = now() if callable(now) else now
    if value is None:
        value = datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError
    return value


def _config(path, expected_owner):
    data = _read(path)
    version = json.loads(data, object_pairs_hook=_pairs).get('schema_version')
    fields = _CONFIG_FIELDS if version == 1 else _CONFIG_V2_FIELDS
    value = _json(data, fields, version=version)
    if type(version) is not int or version not in (1, 2):
        raise ValueError
    if version == 2 and (type(value['readiness_cache_seconds']) is not int or not 0 <= value['readiness_cache_seconds'] <= 30):
        raise ValueError
    _text(value['owner_id'])
    if value['owner_id'] != expected_owner or value['model_name'] != 'deepseek-v4-pro' or value['release_commit'] != _RELEASE:
        raise ValueError
    digest_key = 'readiness_sha256' if version == 1 else 'deployment_acceptance_sha256'
    for name in ('policy_sha256', digest_key):
        if not isinstance(value[name], str) or re.fullmatch('[0-9a-f]{64}', value[name]) is None:
            raise ValueError
    if not isinstance(value['internal_token_env'], str) or re.fullmatch('[A-Z_][A-Z0-9_]*', value['internal_token_env']) is None:
        raise ValueError
    receipt = _text(value['readiness_receipt' if version == 1 else 'deployment_acceptance'], 4096)
    if not Path(receipt).is_absolute() or receipt.startswith(('\\\\', '//')):
        raise ValueError
    base = _text(value['base_url'], 2048)
    origin = urlsplit(base)
    host = origin.hostname
    _ = origin.port
    loopback = host == 'localhost'
    if host and not loopback:
        loopback = ipaddress.ip_address(host).is_loopback
    if (not loopback or origin.scheme not in ('http','https') or origin.username is not None
            or origin.password is not None or origin.path not in ('','/') or origin.query or origin.fragment
            or '?' in base or '#' in base or '\\' in base or any(ord(c) <= 32 for c in base)):
        raise ValueError
    return value


def _verify(value, now):
    data = _read(value['readiness_receipt'])
    if hashlib.sha256(data).hexdigest() != value['readiness_sha256']:
        raise ValueError
    receipt = _json(data, _RECEIPT_FIELDS)
    if receipt['status'] != 'runtime_verified':
        raise ValueError
    for name in ('owner_id', 'model_name', 'policy_sha256', 'release_commit'):
        if receipt[name] != value[name]:
            raise ValueError
    _text(receipt['deployment_id'])
    _text(receipt['host_key_fingerprint'])
    checks = receipt['checks']
    if type(checks) is not dict or set(checks) != _CHECKS or any(v is not True for v in checks.values()):
        raise ValueError
    start, end = _timestamp(receipt['verified_at']), _timestamp(receipt['valid_until'])
    if not start <= _clock(now) < end or not timedelta(0) < end-start <= timedelta(hours=2):
        raise ValueError


def load_platform_runtime(config_path, *, expected_owner, journal_path, now=None, deployment_probe=None):
    """Validate privileged inputs before token access/journal creation. Never starts a server."""
    try:
        value = _config(config_path, expected_owner)
    except Exception:
        raise PlatformRuntimeError('platform_config_invalid') from None
    try:
        if value['schema_version'] == 1:
            _verify(value, now)
        else:
            _acceptance(value, now)
    except Exception:
        code = 'platform_readiness_invalid' if value['schema_version'] == 1 else 'platform_acceptance_invalid'
        raise PlatformRuntimeError(code) from None
    try:
        token = _text(os.environ.get(value['internal_token_env']), 8192)
    except Exception:
        raise PlatformRuntimeError('platform_token_missing') from None
    daily = None
    if value['schema_version'] == 2:
        if not callable(deployment_probe):
            raise PlatformRuntimeError('platform_deployment_probe_required')
        daily = DailyReadiness(value, token, now, deployment_probe)
        if not daily():
            raise PlatformRuntimeError(daily.error_code)
    try:
        client = DeerFlowClient(value['base_url'], token, value['owner_id'])
        executor = PlatformExecutor(journal_path, client, owner_id=value['owner_id'],
                                    model_name=value['model_name'], policy_sha256=value['policy_sha256'])
    except Exception:
        raise PlatformRuntimeError('platform_initialization_failed') from None

    def readiness():
        try:
            _verify(value, now)
            return True
        except Exception:
            return False

    return executor, daily if daily is not None else readiness


# These are privileged local contracts, not invented upstream HTTP endpoints.
_CONFIG_V2_FIELDS = (_CONFIG_FIELDS - {'readiness_receipt', 'readiness_sha256'}) | {
    'deployment_acceptance', 'deployment_acceptance_sha256', 'readiness_cache_seconds'}
_ACCEPTANCE_FIELDS = (_RECEIPT_FIELDS - {'verified_at', 'valid_until'}) | {'accepted_at'}
_IDENTITY = ('owner_id', 'model_name', 'policy_sha256', 'release_commit',
             'deployment_id', 'host_key_fingerprint')
_OBSERVATION_FIELDS = (_ACCEPTANCE_FIELDS - {'accepted_at'}) | {'observed_at'}


def _acceptance(value, now):
    data = _read(value['deployment_acceptance'])
    if hashlib.sha256(data).hexdigest() != value['deployment_acceptance_sha256']:
        raise ValueError
    receipt = _json(data, _ACCEPTANCE_FIELDS, version=2)
    if receipt['status'] != 'deployment_accepted':
        raise ValueError
    for name in _IDENTITY:
        _text(receipt[name])
        if name in value and receipt[name] != value[name]:
            raise ValueError
    checks = receipt['checks']
    if type(checks) is not dict or set(checks) != _CHECKS or any(v is not True for v in checks.values()):
        raise ValueError
    if _timestamp(receipt['accepted_at']) > _clock(now):
        raise ValueError
    return receipt


class DailyReadiness:
    """Zero-model gate for new dispatch, never a command to cancel existing runs.

    Trusted operator callback signature::

        deployment_probe(base_url=..., owner_id=..., internal_token=...,
                         expected_deployment=<read-only identity mapping>) -> dict

    It must observe the running deployment over the pinned/authenticated operator
    channel, perform only read-only checks, and return schema 1, status 'ready',
    the six identity fields, observed_at (aware ISO), and the four exact checks.
    Health alone cannot supply tool_allowlist or sandbox_isolation. No default
    probe is provided because the pinned Gateway exposes no such attestation.
    The callback must bound its I/O deadlines and must not log the token.
    """
    def __init__(self, value, token, now, probe):
        self._value, self._token, self._now, self._probe = dict(value), token, now, probe
        self._checked_at = None
        self._observed_at = None
        self._lock = Lock()
        self.error_code = None

    def __call__(self):
        return self.check()

    def check(self, *, force=False):
        with self._lock:
            return self._check(force)

    def _fail(self, code):
        self._checked_at = None
        self._observed_at = None
        self.error_code = code
        return False

    def _check(self, force):
        try:
            accepted = _acceptance(self._value, self._now)
            current = _clock(self._now)
        except Exception:
            return self._fail('platform_acceptance_invalid')
        if os.environ.get(self._value['internal_token_env']) != self._token:
            return self._fail('platform_token_changed')
        ttl = timedelta(seconds=self._value['readiness_cache_seconds'])
        if (not force and self._checked_at is not None
                and timedelta(0) <= current-self._checked_at < ttl
                and timedelta(0) <= current-self._observed_at <= timedelta(seconds=30)):
            return True
        expected = {name: accepted[name] for name in _IDENTITY}
        try:
            observed = self._probe(base_url=self._value['base_url'], owner_id=self._value['owner_id'],
                internal_token=self._token, expected_deployment=MappingProxyType(expected))
        except Exception:
            return self._fail('platform_readiness_unavailable')
        try:
            if (type(observed) is not dict or set(observed) != _OBSERVATION_FIELDS
                    or type(observed['schema_version']) is not int or observed['schema_version'] != 1):
                raise ValueError
            instant = _timestamp(observed['observed_at'])
            # Re-read clock after the callback: slow or stale evidence cannot pass.
            current = _clock(self._now)
            if not timedelta(0) <= current-instant <= timedelta(seconds=30):
                raise ValueError
        except Exception:
            return self._fail('platform_readiness_evidence_invalid')
        if any(observed[name] != expected[name] for name in _IDENTITY):
            return self._fail('platform_deployment_identity_mismatch')
        checks = observed['checks']
        if (observed['status'] != 'ready' or type(checks) is not dict or set(checks) != _CHECKS
                or any(v is not True for v in checks.values())):
            return self._fail('platform_readiness_checks_failed')
        try:
            _acceptance(self._value, self._now)
        except Exception:
            return self._fail('platform_acceptance_invalid')
        if os.environ.get(self._value['internal_token_env']) != self._token:
            return self._fail('platform_token_changed')
        self._checked_at, self._observed_at = current, instant
        self.error_code = None
        return True
