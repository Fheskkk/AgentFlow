"""全局配置。"""
import os
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent  # tools/pdf_cleaner/

INPUT_DIR = TOOL_DIR / "inputs"
SMOKE_INPUT_DIR = TOOL_DIR / "inputs_smoke"
OUTPUT_DIR = TOOL_DIR / "outputs"
MARKDOWN_DIR = OUTPUT_DIR / "markdown"
CHUNK_DIR = OUTPUT_DIR / "chunks"
JSON_DIR = OUTPUT_DIR / "json"      # 产物目录：AgentFlow 知识库块数组格式

CHUNK_SEP = "---CHUNK_SEP---"
PROMPT_FILE = TOOL_DIR / "prompt.txt"

# 模型配置（activate_env 会从 .env 重新读取）
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
VLM_MODEL = os.environ.get("VLM_MODEL", "qwen-vl-plus")
LLM_API_KEY = ""

# API 请求配置
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "4000"))
LLM_REQUEST_INTERVAL = float(os.environ.get("LLM_REQUEST_INTERVAL", "1.0"))
# 单篇 Markdown 送入 LLM 的字符上限；0 = 不截断
LLM_MAX_INPUT_CHARS = int(os.environ.get("LLM_MAX_INPUT_CHARS", "0"))
# 按 Markdown 1-3 级标题分节后，每节送入 LLM 的上限；超长节再按空行段落切
LLM_SECTION_MAX_CHARS = int(os.environ.get("LLM_SECTION_MAX_CHARS", "8000"))
# 可选的思考模式开关（部分模型支持）；空字符串表示不传
LLM_ENABLE_THINKING = os.environ.get("LLM_ENABLE_THINKING", "").strip()