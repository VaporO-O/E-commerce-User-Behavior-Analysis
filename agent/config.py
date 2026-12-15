"""Load only the nominated provider settings. Never print credentials."""
import os
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def load_provider():
    """Explicit process settings take precedence over a local .env file."""
    path = Path(os.environ.get("AGENT_ENV_FILE") or ROOT / ".env").expanduser()
    if not path.is_file():
        if os.getenv("AGENT_ENV_FILE"):
            raise ValueError("AGENT_ENV_FILE 指定的配置文件不存在")
        return
    from dotenv import dotenv_values
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    file_url = values.get("AGENT_LLM_URL") or values.get("OPENAI_BASE_URL")
    if not file_url:
        return
    parsed = urlsplit(file_url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
        raise ValueError("请检查模型地址，密钥请单独配置")
    url = file_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    # A different endpoint in the shell must never inherit this file's credential.
    if os.environ.get("AGENT_LLM_URL", url) != url:
        return
    os.environ.setdefault("AGENT_LLM_URL", url)
    for key, alias in (("AGENT_API_KEY", "OPENAI_API_KEY"), ("AGENT_MODEL", "OPENAI_MODEL")):
        value = values.get(key) or values.get(alias)
        if value:
            os.environ.setdefault(key, value)
