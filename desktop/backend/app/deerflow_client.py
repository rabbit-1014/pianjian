"""Small synchronous transport for the pinned DeerFlow gateway; no runtime imports.

Snapshots describe platform state only, never artifact quality or task acceptance.
An injected transport has signature (urllib Request, timeout) -> context-managed
binary response with .status and .read(n). It must not follow redirects.
"""
import ipaddress
import json
import math
import secrets
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID


class ClientError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class OutcomeUnknown(ClientError):
    def __init__(self):
        super().__init__('submission_unconfirmed')


@dataclass(frozen=True)
class RunHandle:
    thread_id: str
    run_id: str
    request_id: str


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise ClientError('invalid_identifier') from None
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ClientError('invalid_text')
    return value


def _prompt(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ClientError('invalid_prompt')
    return value


class DeerFlowClient:
    def __init__(self, base_url, internal_token, owner_id, transport=None, timeout=20):
        try:
            u = urlsplit(base_url)
            host = u.hostname
            _ = u.port
            loopback = host == 'localhost'
            if host and not loopback:
                try:
                    loopback = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    pass
            if (not host or u.username is not None or u.password is not None or u.query or u.fragment
                    or u.path not in ('', '/') or u.scheme not in ('http', 'https')
                    or (u.scheme == 'http' and not loopback)
                    or any(ord(c) <= 32 for c in base_url) or '\\' in base_url):
                raise ValueError
        except (ValueError, TypeError):
            raise ClientError('invalid_base_url') from None
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ClientError('invalid_timeout')
        self._base = base_url.rstrip('/')
        self._token = _text(internal_token)
        self._owner = _text(owner_id)
        self._timeout = timeout
        # Avoid environment proxies routing internal credentials elsewhere.
        self._transport = transport or build_opener(ProxyHandler({}), _NoRedirect()).open

    def _request(self, method, path, body=None, *, submission=False, limit=2*1024*1024, key=None, binary=False):
        headers = {'X-DeerFlow-Internal-Token': self._token,
                   'X-DeerFlow-Owner-User-Id': self._owner, 'Accept': 'application/json'}
        if method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            # Native internal workers also satisfy Gateway's double-submit check.
            csrf = secrets.token_urlsafe(64)
            headers.update({'Cookie': 'csrf_token=' + csrf, 'X-CSRF-Token': csrf})
        if key:
            headers['Idempotency-Key'] = key
        try:
            data = None if body is None else json.dumps(body, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError):
            raise ClientError('invalid_body') from None
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = Request(self._base + path, data=data, headers=headers, method=method)
        try:
            with self._transport(req, timeout=self._timeout) as response:
                status = response.status
                if not 200 <= status < 300:
                    if submission and status >= 500:
                        raise OutcomeUnknown()
                    raise ClientError('redirect_rejected' if 300 <= status < 400 else 'http_' + str(status))
                content = response.read(limit + 1)
        except HTTPError as exc:
            code = 'redirect_rejected' if 300 <= exc.code < 400 else 'http_' + str(exc.code)
            uncertain = submission and exc.code >= 500
            exc.close()
            if uncertain:
                raise OutcomeUnknown() from None
            raise ClientError(code) from None
        except ClientError:
            raise
        except Exception:
            if submission:
                raise OutcomeUnknown() from None
            raise ClientError('transport_failed') from None
        if len(content) > limit:
            if submission:
                raise OutcomeUnknown()
            raise ClientError('response_too_large')
        if binary:
            return content
        if not content:
            return {'http_status': status}
        try:
            return json.loads(content)
        except (ValueError, UnicodeError):
            if submission:
                raise OutcomeUnknown() from None
            raise ClientError('invalid_response') from None

    @staticmethod
    def _snapshot(value, thread_id, run_id=None):
        if not isinstance(value, dict) or value.get('thread_id') != thread_id:
            raise ClientError('response_identity_mismatch')
        if run_id is not None and value.get('run_id') != run_id:
            raise ClientError('response_identity_mismatch')
        fields = ('thread_id', 'run_id', 'assistant_id', 'status', 'stop_reason', 'created_at', 'updated_at',
                  'total_input_tokens', 'total_output_tokens', 'total_tokens', 'llm_call_count', 'message_count')
        return {k: value[k] for k in fields if k in value}

    def create_thread(self, thread_id, metadata=None):
        _uuid(thread_id)
        if metadata is not None and not isinstance(metadata, dict):
            raise ClientError('invalid_body')
        value = self._request('POST', '/api/threads', {'thread_id': thread_id, 'metadata': metadata or {}}, submission=True)
        try:
            return self._snapshot(value, thread_id)
        except ClientError:
            raise OutcomeUnknown() from None

    def submit_run(self, thread_id, request_id, prompt, model_name, assistant_id=None):
        _uuid(thread_id)
        _uuid(request_id)
        body = {'input': {'messages': [{'role': 'user', 'content': _prompt(prompt)}]},
                'context': {'model_name': _text(model_name)}}
        if assistant_id is not None:
            body['assistant_id'] = _text(assistant_id)
        value = self._request('POST', f'/api/threads/{thread_id}/runs', body, submission=True, key=request_id)
        try:
            self._snapshot(value, thread_id)
            run_id = _uuid(value.get('run_id'))
        except ClientError:
            raise OutcomeUnknown() from None
        return RunHandle(thread_id, run_id, request_id)

    def _run_path(self, handle):
        _uuid(handle.request_id)
        return f'/api/threads/{_uuid(handle.thread_id)}/runs/{_uuid(handle.run_id)}'

    def get_run(self, handle):
        return self._snapshot(self._request('GET', self._run_path(handle)), handle.thread_id, handle.run_id)

    def get_unique_run(self, handle):
        """Identity fence for the executor's new, private, single-submit thread.

        This is an in-memory-merged list, NOT durable terminal evidence.
        """
        self._run_path(handle)
        value = self._request('GET', f'/api/threads/{handle.thread_id}/runs')
        if not isinstance(value, list) or len(value) != 1:
            raise ClientError('invalid_response')
        return self._snapshot(value[0], handle.thread_id, handle.run_id)

    def get_persisted_terminal_count(self, handle):
        """Only meaningful with a verified unique run in a private new thread.

        The pinned native store counts persisted success/error rows, not active
        memory snapshots. This is NOT a general per-run status API.
        """
        self._run_path(handle)
        value = self._request('GET', f'/api/threads/{handle.thread_id}/token-usage?include_active=false')
        if (not isinstance(value, dict) or value.get('thread_id') != handle.thread_id
                or type(value.get('total_runs')) is not int or value['total_runs'] not in (0, 1)):
            raise ClientError('invalid_response')
        return value['total_runs']

    def get_run_delivery(self, handle):
        """Require the pinned native persisted singleton delivery receipt."""
        value = self._request('GET', self._run_path(handle) + '/events?event_types=run.delivery&limit=2')
        if not isinstance(value, list) or len(value) != 1:
            raise ClientError('invalid_response')
        event = value[0]
        self._snapshot(event, handle.thread_id, handle.run_id)
        if (event.get('event_type') != 'run.delivery' or event.get('category') != 'outputs'
                or type(event.get('seq')) is not int or event['seq'] < 1):
            raise ClientError('invalid_response')
        content = event.get('content')
        if (not isinstance(content, dict) or type(content.get('presented')) is not int
                or content['presented'] < 0 or not isinstance(content.get('by_tool'), dict)):
            raise ClientError('invalid_response')
        paths = content.get('paths')
        lists = [paths, *content['by_tool'].values()]
        for key in ('produced_paths', 'presented_paths', 'matched_paths'):
            if key in content:
                lists.append(content[key])
        if any(not isinstance(items, list) or any(
                not isinstance(path, str) or not path or any(ord(c) < 32 for c in path)
                for path in items) for items in lists):
            raise ClientError('invalid_response')
        if content['presented'] != len(paths):
            raise ClientError('invalid_response')
        produced = content.get('produced_paths', [])
        if produced:
            presented = content.get('presented_paths')
            matched = content.get('matched_paths')
            expected = [path for path in produced if any(
                p.rstrip('/') and (path == p.rstrip('/') or path.startswith(p.rstrip('/') + '/'))
                for p in content['by_tool'].get('present_files', []))]
            if (content.get('satisfied') is not True or not expected or matched != expected
                    or presented != content['by_tool'].get('present_files', [])
                    or not all(path in paths for path in presented)
                    or content.get('verification') != {'source': 'outputs_changed',
                        'requirement': 'present_files_matches_produced_output'}):
                raise ClientError('invalid_response')
        return content

    def cancel_run(self, handle):
        value = self._request('POST', self._run_path(handle) + '/cancel', submission=True)
        if value.get('http_status') not in (202, 204):
            raise ClientError('invalid_response')
        return {**value, 'cancel_requested': True}

    @staticmethod
    def _page_query(before_seq, limit):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ClientError('invalid_page_limit')
        if before_seq is not None and (type(before_seq) is not int or before_seq < 1):
            raise ClientError('invalid_page_cursor')
        return f'?limit={limit}' + (f'&before_seq={before_seq}' if before_seq is not None else '')

    def _message_page(self, path, before_seq, limit, *, thread_page=False):
        value = self._request('GET', path + self._page_query(before_seq, limit))
        if (not isinstance(value, dict) or not isinstance(value.get('data'), list)
                or type(value.get('has_more')) is not bool or len(value['data']) > limit):
            raise ClientError('invalid_response')
        result = {'data': value['data'], 'has_more': value['has_more']}
        if thread_page:
            cursor = value.get('next_before_seq')
            if (value['has_more'] and (type(cursor) is not int or cursor < 1)) or (not value['has_more'] and cursor is not None):
                raise ClientError('invalid_response')
            result['next_before_seq'] = cursor
        return result

    def get_messages(self, thread_id, before_seq=None, limit=50):
        """One backward thread page; caller explicitly controls further retrieval."""
        return self._message_page(f'/api/threads/{_uuid(thread_id)}/messages/page', before_seq, limit, thread_page=True)

    def get_run_messages(self, handle, before_seq=None, limit=50):
        """One backward run page, using the gateway's native data/has_more schema.

        If has_more, the caller can use the earliest returned seq as before_seq.
        """
        return self._message_page(self._run_path(handle) + '/messages', before_seq, limit)

    def download_artifact(self, thread_id, artifact_path, max_bytes=10*1024*1024):
        _uuid(thread_id)
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not 0 < max_bytes <= 10*1024*1024:
            raise ClientError('invalid_byte_limit')
        if (not isinstance(artifact_path, str) or not artifact_path.startswith('mnt/user-data/outputs/')
                or any(c in artifact_path for c in ('\\', '%', ':', '?', '#'))
                or any(ord(c) < 32 for c in artifact_path)
                or any(p in ('', '.', '..') for p in artifact_path.split('/'))):
            raise ClientError('invalid_artifact_path')
        path = quote(artifact_path, safe='/')
        return self._request('GET', f'/api/threads/{thread_id}/artifacts/{path}?download=true', limit=max_bytes, binary=True)

    def download_run_artifacts(self, handle, max_bytes=101*1024*1024):
        """Download the terminal run's native archive, without submitting a run."""
        if type(max_bytes) is not int or not 0 < max_bytes <= 101*1024*1024:
            raise ClientError('invalid_byte_limit')
        return self._request('POST', self._run_path(handle) + '/artifacts/archive',
                             limit=max_bytes, binary=True)
