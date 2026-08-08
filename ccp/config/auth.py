"""鉴权 / /login。对应原版 src/commands/login + credential 存储。

/login 交互配置(Anthropic Compatible):
  Base URL / API Key / Haiku Model / Sonnet Model / Opus Model
存到 ~/.claude/config.json,启动时注入 env(KEXUEHE1L_BASE_URL/KEXUEHE1L_API_KEY/KEXUEHE1L_MODEL)。
也支持环境变量直接配置(env 优先)。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


def _claude_home() -> Path:
    return Path(os.path.expanduser("~/.claude"))


def _config_path() -> Path:
    return _claude_home() / "config.json"


@dataclass
class LoginConfig:
    base_url: str = "https://api.anthropic.com"
    api_key: str = ""
    haiku_model: str = "claude-haiku-4-5-20251001"
    sonnet_model: str = "claude-sonnet-4-6"
    opus_model: str = "claude-opus-4-7"
    default_model: str = "claude-sonnet-4-6"


def load_login_config() -> LoginConfig:
    """读 ~/.claude/config.json 的 login 配置。"""
    cfg = LoginConfig()
    path = _config_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cfg.base_url = data.get("base_url", cfg.base_url)
            cfg.api_key = data.get("api_key", cfg.api_key)
            cfg.haiku_model = data.get("haiku_model", cfg.haiku_model)
            cfg.sonnet_model = data.get("sonnet_model", cfg.sonnet_model)
            cfg.opus_model = data.get("opus_model", cfg.opus_model)
            cfg.default_model = data.get("default_model", cfg.sonnet_model)
        except Exception:
            pass
    return cfg


def save_login_config(cfg: LoginConfig) -> None:
    """保存 login 配置到 ~/.claude/config.json。"""
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing.update({
        "base_url": cfg.base_url,
        "api_key": cfg.api_key,
        "haiku_model": cfg.haiku_model,
        "sonnet_model": cfg.sonnet_model,
        "opus_model": cfg.opus_model,
        "default_model": cfg.default_model,
    })
    path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")


def apply_login_to_env(cfg: LoginConfig | None = None) -> None:
    """把 login 配置注入 env(若 env 未设置则用 login 值)。"""
    cfg = cfg or load_login_config()
    if cfg.base_url:
        os.environ.setdefault("KEXUEHE1L_BASE_URL", cfg.base_url)
    if cfg.api_key:
        os.environ.setdefault("KEXUEHE1L_API_KEY", cfg.api_key)
    if cfg.default_model:
        os.environ.setdefault("KEXUEHE1L_MODEL", cfg.default_model)


def get_api_key_config() -> tuple[str | None, str]:
    """取 (api_key, base_url)。优先 env,其次 login 配置。"""
    key = os.environ.get("KEXUEHE1L_API_KEY")
    base = os.environ.get("KEXUEHE1L_BASE_URL") or "https://api.anthropic.com"
    if not key:
        cfg = load_login_config()
        key = cfg.api_key or None
        if not os.environ.get("KEXUEHE1L_BASE_URL"):
            base = cfg.base_url
    return key, base


def is_logged_in() -> bool:
    """是否已配置 API key(env 或 login)。"""
    return bool(os.environ.get("KEXUEHE1L_API_KEY") or load_login_config().api_key)


async def prompt_login(input_fn=None) -> LoginConfig | None:
    """/login 交互配置。input_fn 为输入回调(REPL 注入);None 时用 builtins.input。

    返回 None 表示用户取消。
    """
    import builtins

    inp = input_fn or builtins.input
    print("\n=== Login Configuration (Anthropic Compatible) ===")
    print("Configure an Anthropic-compatible API endpoint.")
    print("(Press Enter to keep current value)\n")

    cur = load_login_config()

    def ask(label: str, default: str) -> str:
        try:
            val = inp(f"{label} [{default}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            return default
        return val or default

    cfg = LoginConfig(
        base_url=ask("Base URL", cur.base_url),
        api_key=ask("API Key", cur.api_key or ""),
        haiku_model=ask("Haiku Model", cur.haiku_model),
        sonnet_model=ask("Sonnet Model", cur.sonnet_model),
        opus_model=ask("Opus Model", cur.opus_model),
    )
    cfg.default_model = cfg.sonnet_model
    save_login_config(cfg)
    apply_login_to_env(cfg)
    print(f"\nSaved. Base URL: {cfg.base_url}, Model: {cfg.default_model}")
    return cfg
