"""ASR 节点离线测试：无音频透传 / 腾讯云 / OpenAI 兼容 provider / 错误处理。

    python tests/unit/test_asr_node.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.nodes.asr as m_asr                # noqa: E402
from app.core.context import RunContext      # noqa: E402


async def main():
    # 1) 请求未带音频 → 透传 input.query
    ctx = RunContext("r1", {"query": "你好", "variables": {}})
    await m_asr.asr({"id": "a", "config": {"provider": "tencent"}}, ctx)
    assert ctx.outputs["a"] == {"text": "你好"}

    # 2) tencent provider
    async def fake_tencent(url, fmt, engine):
        assert url == "https://example.com/a.wav"
        assert fmt == "wav" and engine == "8k_zh"
        return {"Response": {"Result": "腾讯转写"}}

    m_asr._asr_request = fake_tencent
    ctx2 = RunContext("r2", {"query": "语音输入",
                             "variables": {"audio_url": "https://example.com/a.wav"}})
    await m_asr.asr({"id": "a", "config": {
        "provider": "tencent", "format": "wav", "engine": "8k_zh"}}, ctx2)
    assert ctx2.outputs["a"]["text"] == "腾讯转写"
    assert ctx2.outputs["a"]["raw"]["Response"]["Result"] == "腾讯转写"

    # 3) openai 兼容 provider
    async def fake_openai(url, fmt, model=None):
        assert url == "https://example.com/a.mp3"
        assert model in (None, "whisper-1")
        return {"text": "OpenAI 转写"}

    m_asr._openai_transcribe = fake_openai
    ctx3 = RunContext("r3", {"query": "语音输入",
                             "variables": {"audio_url": "https://example.com/a.mp3"}})
    await m_asr.asr({"id": "a", "config": {"provider": "openai"}}, ctx3)
    assert ctx3.outputs["a"]["text"] == "OpenAI 转写"

    # 4) tencent 返回 Error → 明确抛错
    async def fake_error(url, fmt, engine):
        return {"Response": {"Error": {"Message": "签名失败"}}}

    m_asr._asr_request = fake_error
    try:
        await m_asr.asr({"id": "a", "config": {"provider": "tencent"}}, ctx2)
        raise AssertionError("ASR 错误响应应当抛错")
    except RuntimeError as e:
        assert "签名失败" in str(e)

    # 5) 未知 provider → 配置错误
    try:
        await m_asr.asr({"id": "a", "config": {"provider": "nope"}}, ctx2)
        raise AssertionError("未知 provider 应当报错")
    except ValueError as e:
        assert "不支持的 ASR provider" in str(e)

    print("[PASS] ASR 节点离线测试通过（透传 / tencent / openai / 错误处理）")


if __name__ == "__main__":
    asyncio.run(main())