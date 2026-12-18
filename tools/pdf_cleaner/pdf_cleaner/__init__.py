"""pdf_cleaner：PDF → Markdown → 可编辑提示词清洗 → AgentFlow 知识库块数组 JSON。

本工具独立运行（自包含 env / llm / fs），与 AgentFlow 服务运行时无 import 关系。
运行（在 tools/pdf_cleaner/ 目录下）：

    python -m pdf_cleaner              # 全量流水线（Step1→2→3）
    python -m pdf_cleaner --step 3     # 单步
    python -m pdf_cleaner.smoke_test   # 冒烟（测试 PDF 放 inputs_smoke/）
"""
import os

from . import config
from . import env as _env


def activate_env() -> str:
    """读取 .env，激活 API Key 并把环境变量同步到 config。返回 api_key。"""
    api_key = _env.load_env()
    config.LLM_API_KEY = api_key
    for env_name, attr, cast in (
        ("LLM_MODEL", "LLM_MODEL", str),
        ("VLM_MODEL", "VLM_MODEL", str),
        ("LLM_MAX_TOKENS", "LLM_MAX_TOKENS", int),
        ("LLM_REQUEST_INTERVAL", "LLM_REQUEST_INTERVAL", float),
        ("LLM_MAX_INPUT_CHARS", "LLM_MAX_INPUT_CHARS", int),
        ("LLM_SECTION_MAX_CHARS", "LLM_SECTION_MAX_CHARS", int),
        ("LLM_ENABLE_THINKING", "LLM_ENABLE_THINKING", str),
    ):
        raw = os.getenv(env_name)
        if raw not in (None, ""):
            try:
                setattr(config, attr, cast(raw))
            except ValueError:
                pass
    return api_key