"""结构化输出 schema 工具：校验、转换与字段排序。

节点 config 的 output_schema 支持两种写法：
- 扁平写法：{"field": "string", "count": "integer"}（全部必填，书写简洁）
- JSON Schema 子集：{"type": "object", "properties": {...}, "required": [...]}

这里做本地校验（不依赖模型服务是否支持 response_format=json_schema）与字段定序。
"""
from __future__ import annotations

from typing import Any

_TYPE_NAMES = {
    "string": "字符串", "number": "数字", "integer": "整数", "boolean": "布尔值",
    "array": "数组", "object": "对象", "null": "null",
}


def is_flat_schema(schema: dict) -> bool:
    """扁平写法：所有值都是类型名字符串，例如 {"field": "string"}。"""
    return bool(schema) and all(isinstance(v, str) for v in schema.values())


def to_json_schema(schema: dict) -> dict:
    """把节点 output_schema 转成 API 侧 JSON Schema（扁平写法补成 object schema）。"""
    if is_flat_schema(schema):
        return {
            "type": "object",
            "properties": {k: {"type": v} for k, v in schema.items()},
            "required": list(schema),
            "additionalProperties": False,
        }
    out = dict(schema)
    out.setdefault("type", "object")
    out.setdefault("additionalProperties", False)
    return out


def _type_ok(value: Any, t: str) -> bool:
    if t == "object":
        return isinstance(value, dict)
    if t == "array":
        return isinstance(value, list)
    if t == "string":
        return isinstance(value, str)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "null":
        return value is None
    return True


def _label(path: str) -> str:
    return path or "输出"


def _validate(value: Any, schema: dict, path: str) -> str | None:
    """递归校验 JSON Schema 子集。返回人类可读错误信息或 None。"""
    if not isinstance(schema, dict):
        return None

    if "anyOf" in schema or "oneOf" in schema:
        branches = schema.get("anyOf") or schema.get("oneOf") or []
        errors = [_validate(value, branch, path) for branch in branches]
        if any(err is None for err in errors):
            return None
        return f"字段 {_label(path)} 不满足任一允许的结构"

    if "const" in schema and value != schema["const"]:
        return f"字段 {_label(path)} 必须等于 {schema['const']!r}"

    if "enum" in schema and value not in schema["enum"]:
        return f"字段 {_label(path)} 不在允许值范围: {value!r}"

    expected = schema.get("type")
    if isinstance(expected, str):
        expected_types = [expected]
    elif isinstance(expected, list):
        expected_types = [t for t in expected if isinstance(t, str)]
    else:
        expected_types = []
    if expected_types and not any(_type_ok(value, t) for t in expected_types):
        names = " 或 ".join(_TYPE_NAMES.get(t, t) for t in expected_types)
        return f"字段 {_label(path)} 应为{names}，实际为 {type(value).__name__}"

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            return f"字段 {_label(path)} 长度不能小于 {schema['minLength']}"
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            return f"字段 {_label(path)} 长度不能超过 {schema['maxLength']}"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"字段 {_label(path)} 不能小于 {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"字段 {_label(path)} 不能大于 {schema['maximum']}"

    if isinstance(value, dict):
        for field in schema.get("required") or []:
            if field not in value:
                return f"缺少字段: {field}"
        props = schema.get("properties") or {}
        for key, sub in props.items():
            if key in value:
                err = _validate(value[key], sub, f"{path}.{key}" if path else key)
                if err:
                    return err
        additional = schema.get("additionalProperties", True)
        if additional is not True:
            for key, val in value.items():
                if key in props:
                    continue
                if additional is False:
                    return f"字段 {_label(path)} 包含未声明字段: {key}"
                if isinstance(additional, dict):
                    err = _validate(val, additional, f"{path}.{key}" if path else key)
                    if err:
                        return err

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            err = _validate(item, schema["items"], f"{path}[{i}]")
            if err:
                return err
    return None


def validate_schema(obj: Any, schema: dict) -> str | None:
    """按 output_schema 校验输出对象；通过返回 None，否则返回错误描述。"""
    if not schema:
        return None
    if not isinstance(obj, dict):
        return "输出不是 JSON 对象"
    return _validate(obj, to_json_schema(schema), "")


def order_by_schema(obj: dict, schema: dict) -> dict:
    """按 output_schema 声明的字段顺序重排输出，未声明的字段保持原顺序追加。

    JSON Schema 写法的字段顺序优先取 required 数组：工作流 spec 存在 PostgreSQL
    jsonb 中时对象键会被重排，properties 的书写顺序不可依赖；扁平写法按 schema 键顺序。
    """
    if not schema:
        return obj
    if is_flat_schema(schema):
        order = list(schema)
    else:
        order = list(schema.get("required") or [])
        order += [k for k in (schema.get("properties") or {}) if k not in order]
    ordered = {k: obj[k] for k in order if k in obj}
    ordered.update({k: v for k, v in obj.items() if k not in ordered})
    return ordered