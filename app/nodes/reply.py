"""静态回复节点：不调用任何模型，输出 config.output（模板解析后）。

用途：固定话术、页面/动作信号、结构化占位输出等确定性结果。answer_type 照常声明。
config 示例：
  {"output": {"message": "暂时无法处理该请求", "code": "unsupported"},
   "answer_type": "notice"}
  {"output": {"status": "ok", "item": "{{input.variables.item}}"},
   "answer_type": "structured"}
"""
from app.core.context import RunContext
from app.core.registry import register


@register("reply")
async def reply(node: dict, ctx: RunContext):
    cfg = node.get("config", {})
    result = ctx.resolve(cfg.get("output", {}))
    if not isinstance(result, dict):
        result = {"value": result}
    ctx.set_output(node["id"], result)