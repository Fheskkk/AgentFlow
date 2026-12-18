"""语音识别节点（可选）：把音频 URL 转成文字，供后续节点使用。

支持的 provider（config.provider，缺省 auto）：
- tencent：腾讯云一句话识别（SentenceRecognition，录音文件 URL 方式）；需配置
  TENCENT_SECRET_ID / TENCENT_SECRET_KEY
- openai：OpenAI 兼容 /audio/transcriptions 接口（先下载音频再上传）；使用
  LLM_BASE_URL / LLM_API_KEY 与 config.model（默认 TRANSCRIBE_MODEL=whisper-1）
- auto：配置了腾讯密钥用 tencent，否则用 openai

语义：
- config.url 解析为空（请求没带音频）→ 输出透传 {{input.query}}，工作流照常走
- 有音频 → 调 ASR，输出 {"text": 转写结果, "raw": 完整响应}
- ASR 失败直接抛错（语音场景下没有文本就没有后续，不静默降级）

config 示例：
  {"url": "{{input.variables.audio_url}}", "format": "mp3",
   "provider": "auto", "engine": "16k_zh", "model": "whisper-1"}
"""
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

import httpx

from app.config import settings
from app.core.context import RunContext, UnknownVariable
from app.core.registry import register

ASR_HOST = "asr.tencentcloudapi.com"
ASR_ACTION = "SentenceRecognition"
ASR_VERSION = "2019-06-14"

_AUDIO_TYPES = {
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4",
    "ogg": "audio/ogg", "webm": "audio/webm", "flac": "audio/flac",
}


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _tc3_headers(secret_id: str, secret_key: str, payload: str,
                 action: str) -> dict:
    """腾讯云 TC3 签名（service=asr 固定）。"""
    timestamp = int(time.time())
    date = datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d")
    service = "asr"
    ct = "application/json; charset=utf-8"

    canonical_request = "\n".join([
        "POST", "/", "",
        f"content-type:{ct}\nhost:{ASR_HOST}\nx-tc-action:{action.lower()}\n",
        "content-type;host;x-tc-action",
        hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    ])
    credential_scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join([
        "TC3-HMAC-SHA256", str(timestamp),
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    secret = _hmac_sha256(("TC3" + secret_key).encode(), date)
    secret = _hmac_sha256(secret, service)
    secret = _hmac_sha256(secret, "tc3_request")
    signature = hmac.new(secret, string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()

    return {
        "Authorization": (f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
                          f"SignedHeaders=content-type;host;x-tc-action, "
                          f"Signature={signature}"),
        "Content-Type": ct, "Host": ASR_HOST,
        "X-TC-Action": action, "X-TC-Version": ASR_VERSION,
        "X-TC-Timestamp": str(timestamp),
    }


async def _asr_request(audio_url: str, audio_format: str,
                       engine: str) -> dict:
    """发起腾讯云识别请求并返回完整响应 JSON。独立成函数便于测试注入。"""
    if not settings.tencent_secret_id or not settings.tencent_secret_key:
        raise RuntimeError("provider=tencent 需要配置 TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
    payload = json.dumps({
        "EngSerViceType": engine or "16k_zh",
        "SourceType": 0,
        "VoiceFormat": audio_format or "mp3",
        "Url": audio_url,
    }, separators=(",", ":"))
    headers = _tc3_headers(settings.tencent_secret_id,
                           settings.tencent_secret_key, payload, ASR_ACTION)
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"https://{ASR_HOST}/", headers=headers,
                                 content=payload)
        return resp.json()


async def _openai_transcribe(audio_url: str, audio_format: str,
                             model: str | None = None) -> dict:
    """调用 OpenAI 兼容 /audio/transcriptions 接口。独立成函数便于测试注入。"""
    api_key = settings.effective_transcribe_api_key
    if not api_key:
        raise RuntimeError("provider=openai 需要配置 LLM_API_KEY 或 TRANSCRIBE_API_KEY")
    fmt = (audio_format or "mp3").lower().lstrip(".")
    async with httpx.AsyncClient(timeout=120) as client:
        audio_resp = await client.get(audio_url)
        audio_resp.raise_for_status()
        content_type = (audio_resp.headers.get("content-type")
                        or _AUDIO_TYPES.get(fmt, "application/octet-stream"))
        resp = await client.post(
            f"{settings.effective_transcribe_base_url.rstrip('/')}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": model or settings.transcribe_model},
            files={"file": (f"audio.{fmt}", audio_resp.content, content_type)},
        )
        resp.raise_for_status()
        return resp.json()


@register("asr")
async def asr(node: dict, ctx: RunContext):
    cfg = node.get("config", {})
    try:
        url = ctx.resolve(cfg.get("url", "{{input.variables.audio_url}}"))
    except UnknownVariable:
        url = ""
    url = str(url or "").strip()

    if not url:  # 无音频 → 透传文本，工作流继续
        ctx.set_output(node["id"], {"text": ctx.input.get("query", "")})
        return

    provider = str(cfg.get("provider") or "auto").lower()
    if provider == "auto":
        if settings.tencent_secret_id and settings.tencent_secret_key:
            provider = "tencent"
        elif settings.effective_transcribe_api_key:
            provider = "openai"
        else:
            raise RuntimeError(
                "asr 节点未配置可用 provider：请配置 TENCENT_SECRET_ID/KEY 或 LLM_API_KEY")

    audio_format = cfg.get("format", "mp3")
    if provider == "tencent":
        resp = await _asr_request(url, audio_format,
                                  cfg.get("engine") or cfg.get("engine_type") or "16k_zh")
        data = resp.get("Response", {})
        if "Result" in data:
            ctx.set_output(node["id"], {"text": data["Result"], "raw": resp})
            return
        if "Error" in data:
            raise RuntimeError(f"腾讯云 ASR 失败: {data['Error'].get('Message')}")
        raise RuntimeError(f"腾讯云 ASR 响应异常: {json.dumps(resp, ensure_ascii=False)[:200]}")

    if provider == "openai":
        resp = await _openai_transcribe(url, audio_format, cfg.get("model"))
        text = resp.get("text") if isinstance(resp, dict) else None
        if isinstance(text, str):
            ctx.set_output(node["id"], {"text": text, "raw": resp})
            return
        raise RuntimeError(f"ASR 响应缺少 text: {json.dumps(resp, ensure_ascii=False)[:200]}")

    raise ValueError(f"不支持的 ASR provider: {provider}（支持 auto / tencent / openai）")