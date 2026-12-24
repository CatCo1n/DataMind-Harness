"""
环境变量加载工具
从项目根目录 .env 文件加载环境变量到 os.environ
"""
import os
import urllib.parse
import urllib.request
from pathlib import Path
from dotenv import load_dotenv


def sync_windows_proxy_and_lan_bypass() -> None:
    """Windows 下自动桥接系统代理供 LangSmith / Gemini 等海外服务使用，同时将内网数仓/向量库加入 NO_PROXY 直连。"""
    win_proxies = urllib.request.getproxies()
    if not os.environ.get("HTTPS_PROXY") and win_proxies.get("https"):
        os.environ["HTTPS_PROXY"] = win_proxies["https"]
    if not os.environ.get("HTTP_PROXY") and win_proxies.get("http"):
        os.environ["HTTP_PROXY"] = win_proxies["http"]

    no_proxy = [x.strip() for x in os.environ.get("NO_PROXY", "").split(",") if x.strip()]
    for host in ("localhost", "127.0.0.1"):
        if host not in no_proxy:
            no_proxy.append(host)
    for env_key in ("POSTGRES_URI", "QDRANT_URL", "REDIS_URL", "MONGODB_URI", "MCP_SERVER_URL"):
        raw_url = os.environ.get(env_key, "").strip()
        if raw_url:
            parsed_host = urllib.parse.urlparse(raw_url).hostname
            if parsed_host and parsed_host not in no_proxy:
                no_proxy.append(parsed_host)
    os.environ["NO_PROXY"] = ",".join(no_proxy)
    os.environ["no_proxy"] = os.environ["NO_PROXY"]


def load_env():
    """加载项目根目录的 .env 文件"""
    # 项目根目录：src/agent/../../.env
    project_root = Path(__file__).parent.parent.parent
    env_file = project_root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=True)
    else:
        print(f"⚠️ .env file not found at {env_file}")


def get_env(key: str, default: str = None) -> str:
    """获取环境变量"""
    return os.getenv(key, default)


def get_env_int(key: str, default: int = 0) -> int:
    """获取整数环境变量"""
    return int(os.getenv(key, str(default)))


# 模块加载时自动加载 .env 并同步代理与内网直连分流（确保早于 LangSmith / httpx 客户端初始化）
load_env()
sync_windows_proxy_and_lan_bypass()
#加载进去之后可以直接通过 os.getenv(key, default) 获取 key是键  default是默认值
