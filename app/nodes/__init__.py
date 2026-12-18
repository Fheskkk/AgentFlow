"""导入即注册所有节点类型（main / seeder 里 import app.nodes 触发）。

额外自定义节点可通过环境变量 EXTRA_NODE_MODULES 指定（逗号分隔的模块路径），
模块内用 @register("your_type") 注册即可，无需修改核心代码。
"""
import importlib

from app.config import settings
from app.nodes import (asr, decision, http_request, kb_search, llm_answer,  # noqa: F401
                       llm_intent, reply)

for _module_name in (m.strip() for m in settings.extra_node_modules.split(",") if m.strip()):
    importlib.import_module(_module_name)