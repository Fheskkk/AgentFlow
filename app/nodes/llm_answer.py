"""LLM 回答节点：流式生成（默认）或非流式结构化输出。

流式模式（config.stream 默认 true，适合文字回答）：
- 逐 token 发 token 事件（原始输出，前端气泡用）
- config.sentences=true 时同步发 sentence 事件：按句边界切分 + 去 markdown 的
  展示文本，供逐句 TTS 消费（config.max_sentence_len 可调单句上限，默认 150）

非流式模式（config.stream=false，适合结构化结果）：
- gateway.chat_json 一次生成 + output_schema 校验 + 自愈重试一次
  （把校验错误喂回模型重新生成——流式 token 发出去就收不回了，只对非流式重试）
- config.json_schema=true 时进一步使用模型侧 JSON Schema 严格约束（需模型支持）

config 示例：
  {"answer_type": "chat", "sentences": true, "history_limit": 10,
   "temperature": 0.3, "system": "……", "user": "{{input.query}}"}
  {"answer_type": "action", "stream": false, "json_schema": true,
   "output_schema": {"type": "object", "properties": {...}, "required": [...]},
   "system": "……", "user": "{{input.query}}"}
"""
import json
import re

from app.config import settings
from app.core.context import RunContext
from app.core.events import FlowEvent
from app.core.registry import register
from app.core.schema import order_by_schema, to_json_schema, validate_schema
from app.llm.gateway import get_gateway

# ---- 句切分（供 TTS 消费的 sentence 事件）----
# 中文句末标点与常见英文标点；英文句号容易误切小数（如 0.5%），不单独作为断句符。
_SENT_END = "。！？；!?;\n"
_SOFT_BREAK = "，、；,;:"
MAX_SENT_LEN = 150  # 默认单句上限（常见 TTS 单次请求限制）

_MD_PATTERNS = [
    (re.compile(r"```[\s\S]*?```"), ""),          # 代码块整体去除
    (re.compile(r"`([^`]*)`"), r"\1"),            # 行内代码保留内容
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),    # 图片
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),# 链接保留文字
    (re.compile(r"^#{1,6}\s*", re.M), ""),        # 标题记号
    (re.compile(r"(\*\*|__|\*|~~)"), ""),         # 强调记号
    (re.compile(r"^\s*[-*+]\s+", re.M), ""),      # 无序列表记号
    (re.compile(r"^\s*\d+\.\s+", re.M), ""),      # 有序列表记号
    (re.compile(r"^\s*>\s?", re.M), ""),          # 引用记号
    (re.compile(r"\|"), ""),                      # 表格竖线
]


def clean_for_tts(text: str) -> str:
    """去除 markdown 记号，保留文字内容（机械清洗，无 LLM）。"""
    for pat, repl in _MD_PATTERNS:
        text = pat.sub(repl, text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


class SentenceSplitter:
    """跨 token 流的增量切分器：句末标点即切，超长按软断点/硬切兜底。"""

    def __init__(self, max_len: int = MAX_SENT_LEN):
        self._buf = ""
        self.max_len = max(1, int(max_len))

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        out = []
        while True:
            end = min((self._buf.find(c) for c in _SENT_END
                       if c in self._buf), default=-1)
            if end == -1:
                break
            sent, self._buf = self._buf[:end + 1], self._buf[end + 1:]
            cleaned = clean_for_tts(sent)
            if cleaned:
                out.append(cleaned)
            if not self._buf:
                break
        if len(self._buf) >= self.max_len:        # 无句末标点的超长段
            cut = max(self._buf.rfind(c) for c in _SOFT_BREAK)
            cut = cut + 1 if cut > self.max_len // 2 else self.max_len
            sent, self._buf = self._buf[:cut], self._buf[cut:]
            cleaned = clean_for_tts(sent)
            if cleaned:
                out.append(cleaned)
        return out

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        cleaned = clean_for_tts(rest)
        return [cleaned] if cleaned else []


def _build_messages(cfg: dict, ctx: RunContext) -> list[dict]:
    history = ctx.input.get("history", [])
    limit = int(cfg.get("history_limit", 10))
    messages = []
    system = ctx.resolve(cfg.get("system", ""))
    if system:
        messages.append({"role": "system", "content": str(system)})
    if limit > 0:
        messages += history[-limit:]
    user = ctx.resolve(cfg.get("user", "{{input.query}}"))
    messages.append({"role": "user", "content": str(user)})
    return messages


@register("llm_answer")
async def llm_answer(node: dict, ctx: RunContext):
    cfg = node.get("config", {})
    gateway = get_gateway()
    messages = _build_messages(cfg, ctx)
    model = cfg.get("model") or settings.llm_answer_model
    temperature = float(cfg.get("temperature", 0.7))

    # ---------------- 非流式：结构化输出 + 自愈重试 ----------------
    if not cfg.get("stream", True):
        schema = cfg.get("output_schema") or {}
        api_schema = (to_json_schema(schema)
                      if cfg.get("json_schema") and schema else None)
        result = await gateway.chat_json(model, messages,
                                         temperature=0.0,
                                         enable_thinking=cfg.get("enable_thinking"),
                                         schema=api_schema)
        err = validate_schema(result, schema)
        if err:  # 自愈重试：错误信息喂回模型，重新生成一次
            retry_messages = messages + [
                {"role": "assistant",
                 "content": json.dumps(result, ensure_ascii=False)},
                {"role": "user",
                 "content": f"你的输出不合要求（{err}）。请严格按要求的 JSON 结构重新输出，"
                            "不要输出任何 JSON 以外的内容。"}]
            result = await gateway.chat_json(model, retry_messages,
                                             temperature=0.0,
                                             enable_thinking=cfg.get("enable_thinking"),
                                             schema=api_schema)
            err = validate_schema(result, schema)
            if err:
                raise ValueError(f"JSON 输出重试后仍不合格: {err}")
        if schema:
            result = order_by_schema(result, schema)
        ctx.set_output(node["id"], result)
        return

    # ---------------- 流式：展示文本 + 可选 sentence 事件 ----------------
    splitter = (SentenceSplitter(cfg.get("max_sentence_len", MAX_SENT_LEN))
                if cfg.get("sentences") else None)
    parts: list[str] = []
    async for delta in gateway.chat_stream(model, messages,
                                           temperature=temperature,
                                           enable_thinking=cfg.get("enable_thinking")):
        parts.append(delta)
        yield FlowEvent(type="token", node_id=node["id"],
                        run_id=ctx.run_id, data=delta)
        if splitter is not None:
            for sent in splitter.feed(delta):
                yield FlowEvent(type="sentence", node_id=node["id"],
                                run_id=ctx.run_id, data=sent)

    if splitter is not None:
        for sent in splitter.flush():
            yield FlowEvent(type="sentence", node_id=node["id"],
                            run_id=ctx.run_id, data=sent)

    ctx.set_output(node["id"], {"text": "".join(parts)})