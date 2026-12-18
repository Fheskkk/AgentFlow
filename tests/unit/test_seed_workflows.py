"""种子数据契约离线测试：示例工作流可校验、示例知识库文件可解析。

    python tests/unit/test_seed_workflows.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.nodes  # noqa: E402, F401  注册内置节点
from app.core.orchestrator import Workflow  # noqa: E402
from app.rag.formats import parse_json_doc, parse_kv_doc  # noqa: E402


def main():
    root = Path(__file__).resolve().parents[2]
    wf_files = sorted((root / "seed" / "workflows").glob("*.json"))
    names = set()
    for path in wf_files:
        spec = json.loads(path.read_text(encoding="utf-8"))
        Workflow(spec)  # 校验不通过会抛异常
        name = spec.get("name", path.stem)
        assert isinstance(name, str) and name == path.stem, f"{path.name} 的 name 应与文件名一致"
        names.add(name)
    assert {"knowledge_qa", "customer_service", "support_assistant"} <= names, names

    kb_files = [p for p in sorted((root / "seed" / "kb").rglob("*"))
                if p.is_file() and not p.name.startswith(".")]
    assert kb_files, "示例知识库不应为空"
    for path in kb_files:
        data = path.read_bytes()
        if path.suffix == ".json":
            chunks = parse_json_doc(data, path.name)
            assert chunks and all(c["content"] for c in chunks)
        elif path.suffix == ".txt":
            title, meta = parse_kv_doc(data.decode("utf-8"))
            assert meta, f"{path.name} 应能解析出键值对"
        else:
            raise AssertionError(f"无法解析的示例知识库文件: {path}")
    print(f"[PASS] 种子数据契约测试通过（工作流 {len(wf_files)} 个，知识库文件 {len(kb_files)} 个）")


if __name__ == "__main__":
    main()