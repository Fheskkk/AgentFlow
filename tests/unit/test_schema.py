"""结构化输出 schema 工具离线测试：

    python tests/unit/test_schema.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.schema import order_by_schema, to_json_schema, validate_schema  # noqa: E402


def main():
    flat = {"action": "string", "count": "integer"}
    api = to_json_schema(flat)
    assert api["required"] == ["action", "count"]
    assert api["additionalProperties"] is False
    assert validate_schema({"action": "create", "count": 2}, flat) is None
    assert "缺少字段" in validate_schema({"action": "create"}, flat)
    assert "应为整数" in validate_schema({"action": "create", "count": "2"}, flat)
    assert "未声明字段" in validate_schema(
        {"action": "create", "count": 2, "extra": 1}, flat)
    assert validate_schema(["不是对象"], flat) == "输出不是 JSON 对象"

    schema = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["a", "b"]},
            "items": {"type": "array", "items": {"type": "string"}},
            "score": {"type": "number", "minimum": 0, "maximum": 1},
            "note": {"type": ["string", "null"]},
        },
        "required": ["kind", "items", "score"],
    }
    assert validate_schema(
        {"kind": "a", "items": ["x"], "score": 0.5, "note": None}, schema) is None
    assert "不在允许值范围" in validate_schema(
        {"kind": "c", "items": [], "score": 0.5}, schema)
    assert "不能大于" in validate_schema(
        {"kind": "a", "items": [], "score": 1.5}, schema)
    assert "items[1]" in validate_schema(
        {"kind": "a", "items": ["x", 2], "score": 0.5}, schema)

    ordered = order_by_schema(
        {"extra": 1, "score": 0.5, "kind": "a", "items": []},
        {"type": "object", "properties": {"score": {}, "kind": {}, "items": {}},
         "required": ["kind", "items", "score"]})
    assert list(ordered) == ["kind", "items", "score", "extra"]
    assert list(order_by_schema({"b": 1, "a": 2}, {"a": "string", "b": "integer"})) \
        == ["a", "b"]

    print("[PASS] schema 工具离线测试通过")


if __name__ == "__main__":
    main()