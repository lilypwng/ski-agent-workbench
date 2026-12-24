from __future__ import annotations

from typing import Any

import httpx

from .seed_data import DEFAULT_MODEL_CHAIN


def build_effective_system_prompt(base_prompt: str, anchors: list[dict[str, Any]]) -> str:
    """Append enabled Few-Shot benchmark anchors to the active system prompt."""
    enabled = [a for a in anchors if a.get("enabled") and (a.get("content") or "").strip()]
    if not enabled:
        return base_prompt
    blocks = "\n\n".join(
        f"--- 标杆范文 {idx + 1}：{a.get('title', '')} ---\n{a.get('content', '')}"
        for idx, a in enumerate(enabled)
    )
    return (
        f"{base_prompt}\n\n"
        "【必须严格模仿的标杆范文锚点（请学习以下范文的真实口吻、分段节奏、去广告质感与评论钩子，切勿生硬堆砌）】：\n"
        f"{blocks}"
    )


async def call_gemini_with_fallback(
    parts: list[dict[str, Any]],
    system_instruction: str,
    model_chain: list[str] | None,
    api_key: str,
    json_mode: bool = False,
    temperature: float | None = None,
    enable_google_search: bool = False,
) -> dict[str, Any]:
    """Call Gemini REST API through the prioritized 3-model fallback chain (with optional Google Search grounding)."""
    if not api_key:
        raise ValueError("尚未配置 GEMINI_API_KEY。请点击右上角「⚙️ API配置」填入密钥，或在根目录 .env 中设置。")

    chain = model_chain or DEFAULT_MODEL_CHAIN
    last_err: Exception | None = None

    async with httpx.AsyncClient(timeout=120.0) as client:
        for idx, model in enumerate(chain):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            gen_config: dict[str, Any] = {}
            # Note: Gemini Search Grounding does not allow responseMimeType=application/json simultaneously on all models
            if json_mode and not enable_google_search:
                gen_config["responseMimeType"] = "application/json"
            if temperature is not None:
                gen_config["temperature"] = temperature

            payload: dict[str, Any] = {
                "contents": [{"role": "user", "parts": parts}],
            }
            if system_instruction:
                payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
            if gen_config:
                payload["generationConfig"] = gen_config
            if enable_google_search:
                payload["tools"] = [{"google_search": {}}]

            try:
                resp = await client.post(url, json=payload)
                if resp.status_code >= 400 and enable_google_search:
                    # Fallback without search tool if a preview model rejects tools
                    payload.pop("tools", None)
                    if json_mode:
                        payload.setdefault("generationConfig", {})["responseMimeType"] = "application/json"
                    resp = await client.post(url, json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"{model} HTTP {resp.status_code}: {resp.text[:240]}")
                data = resp.json()
                cand_parts = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [])
                )
                text = "\n".join(p.get("text", "") for p in cand_parts if p.get("text")).strip()
                if not text:
                    raise RuntimeError(f"{model} returned empty text")
                return {
                    "text": text,
                    "modelUsed": model,
                    "fellBack": idx > 0,
                }
            except Exception as exc:
                last_err = exc
                continue

    raise RuntimeError(f"回退链所有模型均请求失败: {last_err}")
