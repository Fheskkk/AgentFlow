"""单次工作流执行的变量上下文。

- input:   请求输入（query / history / variables ...），模板里用 {{input.query}} 引用
- outputs: 各节点输出，节点执行完必须调用 ctx.set_output(node_id, dict)
- 模板语法：{{节点id.字段名}} 或 {{input.字段名}}；列表可用数字下标，如 items.0.name
- 当配置值整体就是单个变量（如 "{{input.variables}}"）时保留原始类型；嵌在字符串里时转为文本
"""
import re
from typing import Any

VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_][a-zA-Z0-9_.-]*)\s*\}\}")


class UnknownVariable(KeyError):
    pass


class RunContext:
    def __init__(self, run_id: str, input_data: dict):
        self.run_id = run_id
        self.input = input_data
        self.outputs: dict[str, dict] = {}

    def set_output(self, node_id: str, result: dict) -> None:
        self.outputs[node_id] = result

    def get_var(self, path: str) -> Any:
        """按路径取值，如 "intent_1.intent" / "input.query" / "hits.0.content"。"""
        parts = path.split(".")
        root = parts[0]
        obj: Any = self.input if root == "input" else self.outputs.get(root)
        if obj is None:
            raise UnknownVariable(f"未定义变量: {path}（引用了未执行的节点或不存在）")
        try:
            for k in parts[1:]:
                if isinstance(obj, dict):
                    obj = obj[k]
                elif isinstance(obj, list):
                    obj = obj[int(k)]
                else:
                    obj = getattr(obj, k)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError) as e:
            raise UnknownVariable(f"变量路径不存在: {path}") from e
        return obj

    def resolve(self, template: Any) -> Any:
        """递归解析配置中的 {{变量}} 引用，str / list / dict 均支持。"""
        if isinstance(template, str):
            exact = VAR_RE.fullmatch(template)
            if exact:
                return self.get_var(exact.group(1))
            return VAR_RE.sub(lambda m: str(self.get_var(m.group(1))), template)
        if isinstance(template, list):
            return [self.resolve(x) for x in template]
        if isinstance(template, dict):
            return {k: self.resolve(v) for k, v in template.items()}
        return template