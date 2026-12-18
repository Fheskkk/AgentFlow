"""环境加载：读取 tools/pdf_cleaner/.env（也可直接用环境变量）。"""
import os
from pathlib import Path

from dotenv import load_dotenv

TOOL_DIR = Path(__file__).resolve().parent.parent


def load_env() -> str:
    """加载 .env 并返回 LLM API Key。"""
    load_dotenv(TOOL_DIR / ".env")
    api_key = os.getenv("LLM_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or ""
    if not api_key or api_key == "your_api_key_here":
        raise ValueError(
            f"请在 {TOOL_DIR / '.env'} 中填写 LLM_API_KEY（可复制 .env.example）")
    os.environ.setdefault("LLM_API_KEY", api_key)
    return api_key