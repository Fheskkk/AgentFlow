"""LLM/VLM 调用（OpenAI 兼容文本接口 + 可选的 DashScope 视觉 OCR）。

文本调用走 OpenAI 兼容端点（LLM_BASE_URL / LLM_API_KEY / LLM_MODEL）；
VLM OCR 走 DashScope 原生 MultiModalConversation（可选，仅扫描件兜底时用到）。
"""
import os
import time

from openai import OpenAI

_client: OpenAI | None = None
_client_key: tuple[str, str] | None = None


def _get_client() -> OpenAI:
    global _client, _client_key
    api_key = os.getenv("LLM_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or ""
    base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
    key = (api_key, base_url)
    if _client is None or _client_key != key:
        _client = OpenAI(api_key=api_key or "unset", base_url=base_url)
        _client_key = key
    return _client


def _thinking_flag(explicit: bool | None) -> bool | None:
    if explicit is not None:
        return explicit
    raw = os.getenv("LLM_ENABLE_THINKING", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


def call_llm(prompt: str, system_prompt: str = "", model: str = "gpt-4o-mini",
             max_tokens: int = 4000, interval: float = 1.0,
             enable_thinking: bool | None = None) -> str:
    """调用 OpenAI 兼容文本模型，含重试与限流。"""
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    extra_body = {}
    thinking = _thinking_flag(enable_thinking)
    if thinking is not None:
        extra_body["enable_thinking"] = thinking

    max_retries = 3
    for attempt in range(max_retries):
        try:
            response = _get_client().chat.completions.create(
                model=model, messages=messages, max_tokens=max_tokens,
                **({"extra_body": extra_body} if extra_body else {}))
            content = response.choices[0].message.content
            if content:
                time.sleep(interval)
                return content
            print(f"  API 返回空内容 (attempt {attempt + 1}/{max_retries})")
        except Exception as e:
            print(f"  API 调用异常 (attempt {attempt + 1}/{max_retries}): {e}")

        if attempt < max_retries - 1:
            wait = 2 ** attempt * 2
            print(f"  等待 {wait}s 后重试...")
            time.sleep(wait)

    raise RuntimeError(f"LLM 调用失败，已重试 {max_retries} 次")


def call_vlm(image_b64: str, prompt: str, model: str = "qwen-vl-plus",
             max_tokens: int = 4000, interval: float = 1.0) -> str:
    """调用 DashScope 视觉模型（需要安装 dashscope 且配置 DASHSCOPE_API_KEY）。"""
    try:
        import dashscope
        from dashscope import MultiModalConversation
    except ImportError as e:
        raise RuntimeError("VLM OCR 需要安装并配置 dashscope（DASHSCOPE_API_KEY）") from e
    api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("LLM_API_KEY") or ""
    if not api_key:
        raise RuntimeError("VLM OCR 需要配置 DASHSCOPE_API_KEY 或 LLM_API_KEY")
    dashscope.api_key = api_key

    img_uri = f"data:image/png;base64,{image_b64}"
    messages = [{
        "role": "user",
        "content": [
            {"image": img_uri},
            {"text": prompt},
        ],
    }]

    max_retries = 3
    for attempt in range(max_retries):
        try:
            response = MultiModalConversation.call(
                model=model, messages=messages, max_tokens=max_tokens)
            if response.status_code == 200:
                time.sleep(interval)
                return response.output.choices[0].message.content[0]["text"]
            print(f"  VLM 调用失败 (attempt {attempt + 1}/{max_retries}): "
                  f"code={response.status_code}, msg={response.message}")
        except Exception as e:
            print(f"  VLM 调用异常 (attempt {attempt + 1}/{max_retries}): {e}")

        if attempt < max_retries - 1:
            wait = 2 ** attempt * 2
            print(f"  等待 {wait}s 后重试...")
            time.sleep(wait)

    raise RuntimeError(f"VLM 调用失败，已重试 {max_retries} 次")