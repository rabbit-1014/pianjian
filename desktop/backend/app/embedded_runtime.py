"""Pinned DeerFlow composition root for one local execution child process.

The caller owns process isolation and must keep stream/state/artifact access
inside this context. Credentials are injected into memory, never configuration
files. This module imports the SDK lazily so missing dependencies fail only
when selecting the embedded execution path.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
from types import SimpleNamespace


ALLOWED_TOOLS = frozenset({'ls', 'read_file', 'write_file', 'present_files'})
_SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z')
_active = False


@contextmanager
def open_embedded_runtime(data_dir, owner_id, thread_id, model_name, api_key, base_url):
    """Yield the actual SDK client, bound to one owner/thread on native SQLite.

    Read credentials from environment in the trusted caller and pass them
    directly. ``model_name`` is also the API model identifier; compatible
    OpenAI chat providers can be selected using a different model/base URL.
    Call stream(..., thread_id=thread_id, user_id=owner_id, user_role='user').
    Native paths are data_dir/users/{owner}/threads/{thread}/user-data/outputs;
    SQLite is data_dir/database/deerflow.db. No model call occurs at creation.
    """
    global _active
    if not all(isinstance(value, str) and _SAFE_ID.fullmatch(value)
               for value in (owner_id, thread_id)):
        raise ValueError('Invalid embedded runtime identity')
    if not all(isinstance(value, str) and value.strip()
               for value in (model_name, api_key, base_url)):
        raise ValueError('Model, API key and base URL are required')
    if _active:
        raise RuntimeError('Embedded runtime requires a dedicated execution process')

    from deerflow.client import DeerFlowClient
    from deerflow.config import paths as paths_module
    from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
    from deerflow.config.extensions_config import ExtensionsConfig, reset_extensions_config, set_extensions_config
    from deerflow.runtime.user_context import reset_current_user, set_current_user
    from deerflow.sandbox.sandbox_provider import reset_sandbox_provider, set_sandbox_provider
    from langgraph.checkpoint.sqlite import SqliteSaver
    from embedded_sandbox import EmbeddedSandboxProvider

    root = Path(data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    database_dir = root / 'database'
    database_dir.mkdir(exist_ok=True)
    empty_skills = root / 'runtime' / 'disabled-skills'
    empty_skills.mkdir(parents=True, exist_ok=True)
    extensions_path = root / 'runtime' / 'disabled-extensions.json'
    extensions_path.write_text('{"mcpServers": {}, "skills": {}, "middlewares": []}', encoding='utf-8')
    config = AppConfig.model_validate({
        'models': [{
            'name': model_name, 'model': model_name,
            'use': 'langchain_openai:ChatOpenAI',
            'api_key': api_key, 'base_url': base_url,
            'use_responses_api': False, 'supports_vision': False,
            'supports_thinking': False, 'max_retries': 0,
        }],
        'sandbox': {'use': 'embedded_sandbox:EmbeddedSandboxProvider'},
        'tools': [
            {'name': name, 'group': 'file', 'use': f'deerflow.sandbox.tools:{name}_tool'}
            for name in ('ls', 'read_file', 'write_file')
        ],
        'tool_groups': [{'name': 'file'}],
        'skills': {'path': str(empty_skills), 'deferred_discovery': False},
        'extensions': {'mcpServers': {}, 'skills': {}, 'middlewares': []},
        'plugins': [], 'acp_agents': {},
        'skill_evolution': {'enabled': False},
        'tool_search': {'enabled': False},
        'title': {'enabled': False}, 'summarization': {'enabled': False},
        'memory': {'enabled': False}, 'task_continuity': {'enabled': False},
        'database': {'backend': 'sqlite', 'sqlite_dir': str(database_dir),
                     'checkpoint_channel_mode': 'full'},
        'authorization': {
            'enabled': True, 'fail_closed': True, 'default_role': 'user',
            'provider': {'use': 'deerflow.authz.rbac:RbacAuthorizationProvider',
                         'config': {'roles': {'user': {
                             'tools': {'allow': sorted(ALLOWED_TOOLS)},
                             'models': {'allow': [model_name]},
                             'skills': {'allow': False},
                             'mcp_servers': {'allow': False},
                         }}}},
        },
    })
    env_values = {
        'DEER_FLOW_EXTENSIONS_CONFIG_PATH': str(extensions_path),
        'DEER_FLOW_HOME': str(root),
        'LANGSMITH_TRACING': 'false', 'LANGCHAIN_TRACING_V2': 'false',
        'LANGFUSE_TRACING': 'false', 'LANGFUSE_TRACING_ENABLED': 'false',
        'MONOCLE_TRACING': 'false',
    }
    previous_env = {name: os.environ.get(name) for name in env_values}
    previous_paths = paths_module._paths
    token = None
    _active = True
    try:
        os.environ.update(env_values)
        paths_module._paths = paths_module.Paths(base_dir=root)
        set_app_config(config)
        AppConfig._apply_singleton_configs(config, {})
        set_extensions_config(ExtensionsConfig())
        token = set_current_user(SimpleNamespace(id=owner_id))
        provider = EmbeddedSandboxProvider(app_data_root=root, owner_id=owner_id, thread_id=thread_id)
        set_sandbox_provider(provider)
        with SqliteSaver.from_conn_string(config.database.checkpointer_sqlite_path) as saver:
            saver.setup()
            yield DeerFlowClient(checkpointer=saver, model_name=model_name,
                                 thinking_enabled=False, subagent_enabled=False,
                                 plan_mode=False, available_skills=set(), environment='local-desktop')
    finally:
        reset_sandbox_provider()
        if token is not None:
            reset_current_user(token)
        reset_extensions_config()
        reset_app_config()
        paths_module._paths = previous_paths
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        _active = False
