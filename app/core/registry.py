"""节点类型注册表。

新增节点类型三步：
1. 在 app/nodes/ 下新建模块，写 handler 并 @register("your_type")
2. handler 签名: async def handler(node: dict, ctx: RunContext) -> AsyncIterator[FlowEvent]
   - 可以是 async generator（流式节点逐事件 yield）
   - 也可以是普通 async 函数（编排器两种都接受）
   - 无论哪种，结束前必须 ctx.set_output(node["id"], {...})
3. 在 app/nodes/__init__.py 里 import 该模块（导入即注册）
"""
from typing import AsyncIterator, Callable

from app.core.context import RunContext
from app.core.events import FlowEvent

NodeHandler = Callable[[dict, RunContext], "AsyncIterator[FlowEvent] | object"]

_REGISTRY: dict[str, NodeHandler] = {}


class UnknownNodeType(KeyError):
    pass


def register(node_type: str):
    def deco(fn):
        if node_type in _REGISTRY:
            raise ValueError(f"节点类型重复注册: {node_type}")
        _REGISTRY[node_type] = fn
        return fn
    return deco


def get_handler(node_type: str) -> NodeHandler:
    if node_type not in _REGISTRY:
        raise UnknownNodeType(
            f"未注册的节点类型: {node_type}（已注册: {sorted(_REGISTRY)}）")
    return _REGISTRY[node_type]


def registered_types() -> list[str]:
    return sorted(_REGISTRY)
