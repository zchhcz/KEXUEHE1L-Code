"""ccp.config 子包。配置鉴权,对应原版 src/utils/config.js + settings/ + claudemd.ts。"""

from ccp.config.settings import (
    get_global_config,
    get_initial_settings,
    get_project_settings,
    merge_settings,
)
from ccp.config.auth import (
    get_api_key_config,
    load_login_config,
    save_login_config,
    prompt_login,
)

__all__ = [
    "get_global_config",
    "get_initial_settings",
    "get_project_settings",
    "merge_settings",
    "get_api_key_config",
    "load_login_config",
    "save_login_config",
    "prompt_login",
]
