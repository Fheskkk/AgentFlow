"""formats 解析契约离线测试（不依赖数据库和 LLM）：

    python tests/unit/test_formats.py

覆盖：.json 块数组严格校验（顶层数组/块 content 非空/meta 为对象/title 可选）、
.txt 键值档案解析、通用标题模板渲染。按扩展名分流，不做内容嗅探。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.rag.formats import parse_json_doc, parse_kv_doc               # noqa: E402
from app.rag.ingest import render_title                               # noqa: E402


def _dump(chunks) -> bytes:
    return json.dumps(chunks, ensure_ascii=False).encode("utf-8")


def _expect_error(data: bytes, *keywords: str, name: str = "测试.json"):
    try:
        parse_json_doc(data, name)
    except ValueError as e:
        for kw in keywords:
            assert kw in str(e), f"错误信息应含「{kw}」，实际: {e}"
        return
    raise AssertionError(f"应当报错: {keywords}")


def test_json_doc_ok():
    chunks = parse_json_doc(_dump(
        [{"content": "正文一", "meta": {"category": "FAQ", "topic": "示例"}},
         {"content": "正文二", "meta": {}}]), "测试.json")
    assert len(chunks) == 2
    assert chunks[0]["meta"]["category"] == "FAQ"
    assert chunks[1]["meta"] == {}


def test_json_doc_title():
    chunks = parse_json_doc(_dump([
        {"title": " 标题一 ", "content": "正文", "meta": {}},
        {"title": "   ", "content": "正文二"},
    ]))
    assert chunks[0]["title"] == "标题一"
    assert "title" not in chunks[1]


def test_json_doc_meta_omitted():
    chunks = parse_json_doc(_dump([{"content": "只有正文"}]))
    assert chunks == [{"content": "只有正文", "meta": {}}]


def test_json_doc_not_array():
    _expect_error(_dump({"content": "对象不是数组"}), "块数组")


def test_json_doc_empty_array():
    _expect_error(_dump([]), "非空")


def test_json_doc_bad_json():
    _expect_error(b"{ not json", "JSON")


def test_json_doc_not_utf8():
    _expect_error(b"\xff\xfe\x00\x01", "UTF-8")


def test_json_doc_block_missing_content():
    _expect_error(_dump([{"content": "好块"}, {"meta": {}}]), "第 2 块")


def test_json_doc_block_empty_content():
    _expect_error(_dump([{"content": "   "}]), "第 1 块")


def test_json_doc_meta_not_object():
    _expect_error(_dump([{"content": "正文", "meta": ["不是对象"]}]), "meta")


def test_json_doc_title_not_string():
    _expect_error(_dump([{"content": "正文", "title": 123}]), "title")


def test_kv_doc_ok():
    title, meta = parse_kv_doc("title：产品说明\n编号：abc123\n分类：示例\n")
    assert meta == {"title": "产品说明", "编号": "abc123", "分类": "示例"}
    assert title == "产品说明"


def test_kv_doc_chinese_title():
    title, meta = parse_kv_doc("标题：会员与积分\n等级：金卡\n")
    assert title == "会员与积分" and meta["等级"] == "金卡"


def test_kv_doc_no_pairs():
    title, meta = parse_kv_doc("没有任何键值对的普通文本\n第二行")
    assert meta == {} and title == ""


def test_kv_doc_colon_ascii():
    _, meta = parse_kv_doc("key: value")
    assert meta == {"key": "value"}


def test_render_title():
    assert render_title({"category": "FAQ", "topic": "退货"}, "【{category}】{topic}") \
        == "【FAQ】退货"
    assert render_title({"category": "FAQ"}, "【{category}】{missing}") == "【FAQ】"
    assert render_title({}, "") == ""


def main():
    for name, fn in sorted({k: v for k, v in globals().items()
                            if k.startswith("test_")}.items()):
        fn()
        print(f"  [PASS] {name}")
    print("[PASS] formats 离线测试全部通过")


if __name__ == "__main__":
    main()