"""对外事件出口过滤与请求模型离线测试：

    python tests/unit/test_api_events.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.api.chat import ChatRequest, _public_event  # noqa: E402
from app.core.events import FlowEvent               # noqa: E402


def main():
    nodes = {"answer"}
    ev = lambda **kw: FlowEvent(run_id="r", **kw)

    assert _public_event(ev(type="node_end", node_id="answer", data={}), nodes) is None
    assert _public_event(ev(type="node_start", node_id="kb", data={"type": "chat"}), nodes) is None
    assert _public_event(ev(type="token", node_id="kb", data="x"), nodes) is None
    assert _public_event(ev(type="sentence", node_id="kb", data="x"), nodes) is None
    assert _public_event(ev(type="node_error", node_id="kb", data={"error": "x"}), nodes) is not None
    assert _public_event(ev(type="node_start", node_id="answer", data={"type": "chat"}), nodes) is not None
    assert _public_event(ev(type="token", node_id="answer", data="x"), nodes) is not None
    assert _public_event(ev(type="sentence", node_id="answer", data="x"), nodes) is not None
    assert _public_event(ev(type="workflow_end", data={"status": "ok"}), nodes) is not None
    # answer_nodes 为空时所有节点都视为回答节点
    assert _public_event(ev(type="node_start", node_id="kb", data=None), set()) is not None
    assert _public_event(ev(type="token", node_id="kb", data="x"), set()) is not None

    req = ChatRequest(workflow="knowledge_qa", query="q")
    assert req.variables == {} and req.chatId is None
    print("[PASS] 对外事件出口过滤离线测试通过")


if __name__ == "__main__":
    main()
