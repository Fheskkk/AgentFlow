"""意图识别 / 结构化抽取节点：非流式短输出，结果供条件边引用。

配置与 llm_answer 的非流式模式基本一致（prompt/system、user、output_schema、
json_schema、model、temperature、enable_thinking）。无依赖的分类节点与检索节点
会被编排器自动并发，多个判断可以合并为一次结构化输出以减少往返延迟。

config 示例：
  {"model": "gpt-4o-mini",
   "prompt": "把用户问题分类为……只输出 JSON：{\\"intent\\": \\"...\\"}",
   "output_schema": {"intent": "string", "reason": "string"}}
"""
import json

from app.core.context import RunContext
from app.core.registry import register
from app.core.schema import order_by_schema, to_json_schema, validate_schema
from app.llm.gateway import get_gateway


@register("llm_intent")
async def llm_intent(node: dict, ctx: RunContext):
    cfg = node.get("config", {})
    prompt = ctx.resolve(cfg.get("prompt", cfg.get("system", "")))
    messages = []
    if prompt:
        messages.append({"role": "system", "content": str(prompt)})
    user = ctx.resolve(cfg.get("user", "{{input.query}}"))
    messages.append({"role": "user", "content": str(user)})

    schema = cfg.get("output_schema") or {}
    api_schema = to_json_schema(schema) if cfg.get("json_schema") and schema else None
    gateway = get_gateway()
    kwargs = {}
    if cfg.get("temperature") is not None:
        kwargs["temperature"] = float(cfg["temperature"])
    if cfg.get("enable_thinking") is not None:
        kwargs["enable_thinking"] = cfg.get("enable_thinking")
    if api_schema is not None:
        kwargs["schema"] = api_schema

    result = await gateway.chat_json(cfg.get("model"), messages, **kwargs)
    if schema:
        err = validate_schema(result, schema)
        if err:  # 自愈重试一次：把校验错误喂回模型
            retry_messages = messages + [
                {"role": "assistant",
                 "content": json.dumps(result, ensure_ascii=False)},
                {"role": "user",
                 "content": f"你的输出不合要求（{err}）。请严格按要求的 JSON 结构重新输出，"
                            "不要输出任何 JSON 以外的内容。"}]
            result = await gateway.chat_json(cfg.get("model"), retry_messages, **kwargs)
            err = validate_schema(result, schema)
            if err:
                raise ValueError(f"结构化输出重试后仍不合格: {err}")
        result = order_by_schema(result, schema)
    ctx.set_output(node["id"], result)