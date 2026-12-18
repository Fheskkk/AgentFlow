"""决策节点：一次输出多个结构化判定（choice / noul / score），供条件边引用。

支持两种后端（node config.backend，缺省取配置 DECISION_BACKEND，默认 llm）：
- llm（默认）：调用任意 OpenAI 兼容模型，返回结构统一的 answers；
- systemone：调用 TypeSafe System One 兼容决策模型（需配置 DECISION_API_URL）。

问题类型：
- choice：从 criteria 选项中选一个，返回 {"choice": "<选项>", "confidence": 0~1}
- noul：是非概率，返回 {"noul": 0~1}（1 = 是，0 = 否）
- score：量表打分，返回 {"score": 数值}（建议 0~1；可附 criteria 档位说明）

config 示例：
  {"backend": "llm",
   "state": {"content": "{{input.query}}"},
   "questions": {
     "intent": {"type": "choice", "instructions": "用户的核心诉求是什么？",
                "criteria": {"faq": "咨询知识/政策", "action": "需要生成结构化操作结果",
                             "chat": "闲聊问候"}},
     "urgent": {"type": "noul", "instructions": "是否要求立即处理？"}
   }}

输出（ctx.set_output）形如：
  {"answers": {"intent": {"type": "choice", "choice": "faq", ...},
               "urgent": {"type": "noul", "noul": 0.0, ...}},
   "backend": "llm", "model": "..."}
条件边可直接引用，如 {{route_1.answers.intent.choice}}。
"""
import json

from app.config import settings
from app.core.context import RunContext
from app.core.registry import register
from app.llm.gateway import get_gateway

_QUESTION_TYPES = ("choice", "noul", "score")


def _options(question: dict) -> dict[str, str]:
    criteria = question.get("criteria")
    if isinstance(criteria, dict):
        return {str(k): str(v) for k, v in criteria.items()}
    if isinstance(criteria, list):
        return {str(x): "" for x in criteria}
    return {}


def _validate_questions(questions: dict) -> None:
    if not isinstance(questions, dict) or not questions:
        raise ValueError("决策节点缺少 questions（对象，按问题 ID 组织）")
    for qid, q in questions.items():
        if not isinstance(q, dict):
            raise ValueError(f"问题 {qid} 必须是对象")
        qtype = str(q.get("type", "choice")).lower()
        if qtype not in _QUESTION_TYPES:
            raise ValueError(f"问题 {qid} 的类型不支持: {qtype}（支持 {_QUESTION_TYPES}）")
        if qtype == "choice" and not _options(q):
            raise ValueError(f"choice 问题 {qid} 需要非空的 criteria（对象或数组）")


def _build_messages(state, questions: dict, instructions: str | None) -> list[dict]:
    q_spec = {}
    for qid, q in questions.items():
        q_spec[qid] = {k: v for k, v in q.items() if k in ("type", "instructions", "criteria")}
    system = (
        "你是一个精确的结构化决策器。根据用户提供的 state 和问题列表，对每个问题给出判断。\n"
        "只输出一个 JSON 对象，不要输出任何其他文字，格式：\n"
        '{"answers": {"<问题ID>": {...}}}\n'
        "每个问题的答案对象必须包含对应类型的结果字段：\n"
        "- choice：从 criteria 的选项键中选择一个，返回 "
        '{"choice": "<选项键>", "confidence": 0~1, "reason": "<简短理由>"}\n'
        "- noul：判断「是」的概率，返回 "
        '{"noul": 0~1 的小数（1=是，0=否）, "reason": "<简短理由>"}\n'
        "- score：按题目语义打分，返回 "
        '{"score": 数值（建议 0~1，按 criteria 顺序由低到高）, "reason": "<简短理由>"}\n'
        "criteria 的键或值都是判断依据；没有把握时也必须在允许范围内给出最可能的结果。"
    )
    if instructions:
        system += f"\n\n补充要求：{instructions}"
    state_text = (json.dumps(state, ensure_ascii=False, indent=2)
                  if isinstance(state, (dict, list)) else str(state))
    user = (
        "【state】\n" + state_text + "\n\n"
        "【问题】\n" + json.dumps(q_spec, ensure_ascii=False, indent=2)
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _api_schema(questions: dict) -> dict:
    """可选 JSON Schema（config.json_schema=true 时使用）。"""
    props = {}
    for qid, q in questions.items():
        qtype = str(q.get("type", "choice")).lower()
        if qtype == "choice":
            opts = list(_options(q))
            choice_props = {"choice": {"type": "string", "enum": opts},
                            "confidence": {"type": "number"},
                            "reason": {"type": "string"}}
            required = ["choice"]
        elif qtype == "noul":
            choice_props = {"noul": {"type": "number"}, "reason": {"type": "string"}}
            required = ["noul"]
        else:
            choice_props = {"score": {"type": "number"},
                            "label": {"type": "string"},
                            "reason": {"type": "string"}}
            required = ["score"]
        props[qid] = {"type": "object", "properties": choice_props,
                      "required": required, "additionalProperties": False}
    return {
        "type": "object",
        "properties": {
            "answers": {"type": "object", "properties": props,
                        "required": list(questions),
                        "additionalProperties": False},
        },
        "required": ["answers"],
        "additionalProperties": False,
    }


def _normalize_answers(data, questions: dict, model: str) -> dict:
    """校验并归一 LLM 输出；返回与 systemone 风格一致的 answers 结构。"""
    if not isinstance(data, dict):
        raise ValueError("输出不是 JSON 对象")
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise ValueError("输出缺少 answers 对象")
    errors: list[str] = []
    normalized: dict[str, dict] = {}
    for qid, q in questions.items():
        qtype = str(q.get("type", "choice")).lower()
        ans = answers.get(qid)
        if qtype == "choice" and isinstance(ans, str):
            ans = {"choice": ans}
        elif qtype == "noul" and isinstance(ans, (bool, int, float)):
            ans = {"noul": ans}
        elif qtype == "score" and isinstance(ans, (int, float)) and not isinstance(ans, bool):
            ans = {"score": ans}
        if not isinstance(ans, dict):
            errors.append(f"{qid}: 缺少答案对象")
            continue
        reason = str(ans.get("reason", "") or "").strip()
        if qtype == "choice":
            options = _options(q)
            choice = ans.get("choice")
            if not isinstance(choice, str) or choice not in options:
                errors.append(f"{qid}: choice 必须是 {list(options)} 之一，实际 {choice!r}")
                continue
            item = {"type": "choice", "choice": choice}
            conf = ans.get("confidence")
            if conf is not None and not isinstance(conf, bool):
                try:
                    item["confidence"] = max(0.0, min(1.0, float(conf)))
                except (TypeError, ValueError):
                    errors.append(f"{qid}: confidence 应为数字")
                    continue
            if reason:
                item["reason"] = reason
            normalized[qid] = item
        elif qtype == "noul":
            raw = ans.get("noul")
            if isinstance(raw, bool):
                value = 1.0 if raw else 0.0
            else:
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    errors.append(f"{qid}: noul 应为 0~1 的数字，实际 {raw!r}")
                    continue
            if not 0.0 <= value <= 1.0:
                errors.append(f"{qid}: noul 应在 0~1 之间，实际 {value}")
                continue
            item = {"type": "noul", "noul": value}
            if reason:
                item["reason"] = reason
            normalized[qid] = item
        else:  # score
            raw = ans.get("score")
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                try:
                    if isinstance(raw, bool):
                        raise TypeError
                    raw = float(raw)
                except (TypeError, ValueError):
                    errors.append(f"{qid}: score 应为数字，实际 {raw!r}")
                    continue
            item = {"type": "score", "score": raw}
            for key in ("label", "reason"):
                if ans.get(key):
                    item[key] = str(ans[key])
            normalized[qid] = item
    if errors:
        raise ValueError("；".join(errors))
    return {"answers": normalized, "backend": "llm", "model": model}


async def _decide_with_llm(cfg: dict, state, questions: dict) -> dict:
    gateway = get_gateway()
    model = cfg.get("model") or settings.llm_intent_model
    messages = _build_messages(state, questions, cfg.get("instructions"))
    kwargs = {"temperature": 0.0}
    if cfg.get("enable_thinking") is not None:
        kwargs["enable_thinking"] = cfg.get("enable_thinking")
    if cfg.get("json_schema"):
        kwargs["schema"] = _api_schema(questions)

    data = await gateway.chat_json(model, messages, **kwargs)
    try:
        return _normalize_answers(data, questions, model)
    except ValueError as first_err:
        # 自愈重试一次：把校验错误与上次输出喂回模型
        retry_messages = messages + [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {"role": "user",
             "content": f"你的输出不合要求（{first_err}）。请严格按要求的 JSON 结构重新输出，"
                        "不要输出任何 JSON 以外的内容。"}]
        data = await gateway.chat_json(model, retry_messages, **kwargs)
        try:
            return _normalize_answers(data, questions, model)
        except ValueError as err:
            raise ValueError(f"决策输出重试后仍不合格: {err}") from err


@register("decision")
async def decision(node: dict, ctx: RunContext):
    cfg = ctx.resolve(node.get("config", {}))
    state = cfg.get("state")
    if state is None:  # 未显式给 state 时默认判定用户输入
        state = {"content": ctx.input.get("query", "")}
    questions = cfg.get("questions")
    _validate_questions(questions)

    backend = str(cfg.get("backend") or settings.decision_backend or "llm").lower()
    if backend in ("systemone", "system_one", "typesafe"):
        result = await get_gateway().decision(state, questions, model=cfg.get("model"))
    elif backend == "llm":
        result = await _decide_with_llm(cfg, state, questions)
    else:
        raise ValueError(f"不支持的决策后端: {backend}（支持 llm / systemone）")
    ctx.set_output(node["id"], result)