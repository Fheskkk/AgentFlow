"""外部 HTTP 调用节点。config 里的值全部支持 {{变量}} 引用。

config 示例:
  {"url": "https://api.example.com/tickets", "method": "POST",
   "params": {"source": "agentflow"},
   "json": {"query": "{{input.query}}", "intent": "{{intent_1.intent}}"},
   "headers": {"Authorization": "Bearer xxx"}, "timeout": 30,
   "raise_for_status": false}

输出：{"status": 状态码, "body": 响应体（JSON 或 {"text": 前 2000 字}）, "headers": 响应头}
"""
import httpx

from app.core.context import RunContext
from app.core.registry import register


@register("http_request")
async def http_request(node: dict, ctx: RunContext):
    cfg = ctx.resolve(node.get("config", {}))  # 递归解析配置中的变量引用
    url = cfg.get("url")
    if not url:
        raise ValueError(f"HTTP 节点 {node['id']} 缺少 url")
    kwargs = {}
    for key in ("params", "headers", "json", "data", "content"):
        if key in cfg and cfg[key] is not None:
            kwargs[key] = cfg[key]
    async with httpx.AsyncClient(timeout=float(cfg.get("timeout", 30))) as client:
        resp = await client.request(str(cfg.get("method", "GET")).upper(),
                                    str(url), **kwargs)
    if cfg.get("raise_for_status"):
        resp.raise_for_status()
    try:
        body = resp.json()
    except ValueError:
        body = {"text": resp.text[:2000]}
    ctx.set_output(node["id"], {"status": resp.status_code, "body": body,
                                "headers": dict(resp.headers)})