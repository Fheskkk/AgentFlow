"""工作流执行器：DAG + 条件边，无依赖节点并发执行，事件全链路流式透传（不缓冲）。

设计要点：
- 每个节点是一个 async handler（流式节点是 async generator，可逐 token yield 事件）
- 无依赖的节点通过 TaskGroup 并发执行（例如检索与分类可同时发起）
- 条件边语义（同一节点有多条出边时）：
  * when 边：条件通过则激活，多条通过则全部激活（并行分支）
  * 无条件边：始终激活
  * default 边：仅当没有任何 when 边通过时激活（兜底分支）
- 入边全部解析后仍无激活的节点 → 跳过，并继续向其后继传播"跳过"
- 事件经无界 asyncio.Queue 立刻送出，任何一层都不攒批
"""
import asyncio
import uuid
from collections import defaultdict
from typing import AsyncIterator

from app.core.context import RunContext
from app.core.events import FlowEvent
from app.core.registry import UnknownNodeType, get_handler

_LEAF_OPS = ("eq", "ne", "in", "contains", "gt", "gte", "lt", "lte")


class WorkflowError(Exception):
    pass


class Workflow:
    def __init__(self, spec: dict):
        if not isinstance(spec, dict):
            raise WorkflowError("工作流定义必须是 JSON 对象")
        self.spec = spec
        raw_nodes = spec.get("nodes")
        if not isinstance(raw_nodes, list) or not raw_nodes:
            raise WorkflowError("工作流必须包含非空的 nodes 数组")
        for n in raw_nodes:
            if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not n["id"]:
                raise WorkflowError("每个节点必须是对象且包含非空的 id")
        self.nodes: dict[str, dict] = {n["id"]: n for n in raw_nodes}
        if len(self.nodes) != len(raw_nodes):
            raise WorkflowError("存在重复的节点 id")
        edges = spec.get("edges", [])
        if not isinstance(edges, list):
            raise WorkflowError("edges 必须是数组")
        self.edges: list[dict] = edges
        self._validate()

    # ---------------- 校验 ----------------

    def _validate(self) -> None:
        for n in self.nodes.values():
            if "type" not in n:
                raise WorkflowError(f"节点 {n['id']} 缺少 type")
            try:
                get_handler(n["type"])
            except UnknownNodeType as e:
                raise WorkflowError(str(e)) from e
        for e in self.edges:
            if not isinstance(e, dict):
                raise WorkflowError(f"边必须是对象: {e}")
            if e.get("from") not in self.nodes or e.get("to") not in self.nodes:
                raise WorkflowError(f"边引用了不存在的节点: {e}")
            if "when" in e:
                self._validate_condition(e["when"])
            if "default" in e and not isinstance(e["default"], bool):
                raise WorkflowError(f"边的 default 必须是布尔值: {e}")
        answer_nodes = self.spec.get("answer_nodes")
        if answer_nodes is not None and not isinstance(answer_nodes, list):
            raise WorkflowError("answer_nodes 必须是节点 id 数组")
        for nid in answer_nodes or []:
            if nid not in self.nodes:
                raise WorkflowError(f"answer_nodes 引用了不存在的节点: {nid}")
        self._check_acyclic()

    @classmethod
    def _validate_condition(cls, cond) -> None:
        if not isinstance(cond, dict) or not cond:
            raise WorkflowError(f"条件必须是非空对象: {cond}")
        if "and" in cond or "or" in cond:
            if set(cond) - {"and", "or"}:
                raise WorkflowError(f"组合条件只允许 and / or 字段: {cond}")
            if "and" in cond and "or" in cond:
                raise WorkflowError(f"同一条件中不能同时出现 and 与 or: {cond}")
            key = "and" if "and" in cond else "or"
            items = cond[key]
            if not isinstance(items, list) or not items:
                raise WorkflowError(f"组合条件 {key} 必须是非空数组: {cond}")
            for item in items:
                cls._validate_condition(item)
            return
        var = cond.get("var")
        if not isinstance(var, str) or not var:
            raise WorkflowError(f"条件缺少 var: {cond}")
        ops = [k for k in cond if k != "var"]
        if not ops:
            raise WorkflowError(f"条件缺少比较运算: {cond}")
        for op in ops:
            if op not in _LEAF_OPS:
                raise WorkflowError(f"不支持的条件运算 {op}: {cond}")
        if "in" in cond and not isinstance(cond["in"], list):
            raise WorkflowError(f"in 运算需要数组: {cond}")

    def _check_acyclic(self) -> None:
        indeg = {nid: 0 for nid in self.nodes}
        adj: dict[str, list[str]] = defaultdict(list)
        for e in self.edges:
            indeg[e["to"]] += 1
            adj[e["from"]].append(e["to"])
        stack = [nid for nid, d in indeg.items() if d == 0]
        seen = 0
        while stack:
            nid = stack.pop()
            seen += 1
            for t in adj[nid]:
                indeg[t] -= 1
                if indeg[t] == 0:
                    stack.append(t)
        if seen != len(self.nodes):
            raise WorkflowError("工作流中存在环（当前仅支持 DAG）")

    # ---------------- 条件边 ----------------

    @staticmethod
    def _condition_leaf(cond: dict, ctx: RunContext) -> bool:
        val = ctx.get_var(cond["var"])
        for op in (k for k in cond if k != "var"):
            expected = cond[op]
            if op == "eq":
                ok = val == expected
            elif op == "ne":
                ok = val != expected
            elif op == "in":
                ok = val in expected
            elif op == "contains":
                if isinstance(val, (list, tuple, set, dict)):
                    ok = expected in val
                else:
                    ok = str(expected) in str(val)
            elif op in ("gt", "gte", "lt", "lte"):
                try:
                    left, right = float(val), float(expected)
                except (TypeError, ValueError) as exc:
                    raise WorkflowError(
                        f"条件 {op} 需要数值比较: {cond['var']}={val!r}, {expected!r}") from exc
                ok = {"gt": left > right, "gte": left >= right,
                      "lt": left < right, "lte": left <= right}[op]
            else:
                raise WorkflowError(f"不支持的条件运算: {cond}")
            if not ok:
                return False
        return True

    @staticmethod
    def _cond_passes(cond: dict, ctx: RunContext) -> bool:
        if "and" in cond:   # 组合条件：全部满足
            return all(Workflow._cond_passes(c, ctx) for c in cond["and"])
        if "or" in cond:    # 组合条件：任一满足
            return any(Workflow._cond_passes(c, ctx) for c in cond["or"])
        return Workflow._condition_leaf(cond, ctx)

    def _active_outgoing(self, node_id: str, ctx: RunContext) -> set[str]:
        edges = [e for e in self.edges if e["from"] == node_id]
        passed = [e for e in edges
                  if e.get("when") and self._cond_passes(e["when"], ctx)]
        active: set[str] = set()
        for e in edges:
            if e.get("when"):
                if e in passed:
                    active.add(e["to"])
            elif e.get("default"):
                if not passed:  # 没有任何 when 边命中 → 兜底
                    active.add(e["to"])
            else:
                active.add(e["to"])  # 无条件边：始终激活
        return active

    # ---------------- 执行 ----------------

    async def run(self, input_data: dict | None = None,
                  run_id: str | None = None) -> AsyncIterator[FlowEvent]:
        run_id = run_id or uuid.uuid4().hex
        ctx = RunContext(run_id, input_data or {})

        incoming: dict[str, int] = {nid: 0 for nid in self.nodes}
        outgoing: dict[str, list[dict]] = defaultdict(list)
        for e in self.edges:
            outgoing[e["from"]].append(e)
            incoming[e["to"]] += 1

        # remaining: 尚未解析的入边数; active: 已激活的入边数; done: 已结束/跳过
        state = {nid: {"remaining": incoming[nid], "active": 0, "done": False}
                 for nid in self.nodes}
        queue: asyncio.Queue = asyncio.Queue()  # 无界：token 即进即出，不做缓冲节流
        tg: asyncio.TaskGroup | None = None

        async def execute_node(node_id: str) -> None:
            node = self.nodes[node_id]
            # 节点 config 声明 answer_type 时，node_start 即带出——
            # 下游在内容生成前完成路由，type 在协议层而不在答案载荷里
            at = node.get("config", {}).get("answer_type")
            data = {"type": ctx.resolve(at)} if at else None
            await queue.put(FlowEvent(type="node_start", node_id=node_id,
                                      run_id=run_id, data=data))
            try:
                handler = get_handler(node["type"])
                result = handler(node, ctx)
                if hasattr(result, "__anext__"):          # async generator（流式节点）
                    async for ev in result:
                        await queue.put(ev)
                else:                                     # 普通 coroutine
                    await result
                if node_id not in ctx.outputs:
                    raise WorkflowError(
                        f"节点 {node_id}({node['type']}) 执行完但未调用 ctx.set_output 写入输出")
                await queue.put(FlowEvent(type="node_end", node_id=node_id,
                                          run_id=run_id, data=ctx.outputs[node_id]))
            except Exception as exc:
                await queue.put(FlowEvent(
                    type="node_error", node_id=node_id, run_id=run_id,
                    data={"error": f"{type(exc).__name__}: {exc}"}))
                raise  # TaskGroup 会取消其余节点任务
            await propagate(node_id, succeeded=True)

        async def propagate(node_id: str, succeeded: bool) -> None:
            """节点结束（或被跳过）后：解析出边 → 激活/跳过后继节点。"""
            state[node_id]["done"] = True
            active = self._active_outgoing(node_id, ctx) if succeeded else set()
            for e in outgoing[node_id]:
                target = e["to"]
                if target in active:
                    state[target]["active"] += 1
                state[target]["remaining"] -= 1
                if state[target]["remaining"] > 0:
                    continue
                # 入边全部解析完毕：有激活 → 执行；无激活 → 跳过并继续传播
                if state[target]["active"] > 0 and not state[target]["done"]:
                    assert tg is not None
                    tg.create_task(execute_node(target))
                elif not state[target]["done"]:
                    await propagate(target, succeeded=False)

        async def driver() -> None:
            nonlocal tg
            try:
                async with asyncio.TaskGroup() as tg_:
                    tg = tg_
                    roots = [nid for nid in self.nodes if incoming[nid] == 0]
                    if not roots:
                        raise WorkflowError("工作流没有入口节点")
                    for nid in roots:
                        tg.create_task(execute_node(nid))
                await queue.put(FlowEvent(type="workflow_end", run_id=run_id,
                                          data={"status": "ok"}))
            except* Exception as eg:
                first = eg.exceptions[0]
                await queue.put(FlowEvent(
                    type="workflow_end", run_id=run_id,
                    data={"status": "error",
                          "error": f"{type(first).__name__}: {first}"}))
            finally:
                await queue.put(None)  # 结束哨兵

        driver_task = asyncio.create_task(driver())
        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield ev
        finally:
            # 消费方提前断开（客户端断连）时取消执行，避免孤儿任务
            if not driver_task.done():
                driver_task.cancel()
                try:
                    await driver_task
                except BaseException:
                    pass