"""接 LLM（OpenAI 兼容接口）。

现在接的是 OpenCode Go 的网关：`https://opencode.ai/inference/go/openai/v1`。
两个必须遵守的细节（实测踩出来的）：

1. **必须带 `x-opencode-session`**——少了直接 400 `MissingSessionID`。
2. **要带自己的 User-Agent**——官方要求客户端自报家门，别用通用库的名字。

**没有 LLM 也能跑**：`enabled()` 为假时，页面走规则路由（见 `ask.py`）。
凭证过期（401）时也退回规则路由，页面不会变成一块砖。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx

from .config import ROOT, settings

#: 同时最多几个模型请求在飞（首页一次可能要十几条摘要）
_GATE = asyncio.Semaphore(3)


class LLMError(RuntimeError):
    """LLM 调不通。页面会退回规则路由。"""


def enabled() -> bool:
    return bool(settings.llm_api_key and settings.llm_base_url)


def _headers() -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
        "User-Agent": settings.llm_user_agent,
    }
    # 只有 OpenCode Go 网关强制要这个头（少了直接 400 MissingSessionID），别的接口别乱加
    if settings.llm_session_id and "opencode.ai" in settings.llm_base_url:
        headers["x-opencode-session"] = settings.llm_session_id
    return headers


async def chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """一次对话。返回原始 JSON（choices[0].message）。"""
    if not enabled():
        raise LLMError("没配 LLM_API_KEY / LLM_BASE_URL")

    payload: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        # 推理模型会把 token 花在 reasoning 上，max_tokens 给小了正文就是空的
        "max_tokens": settings.llm_max_tokens,
    }
    if tools:
        payload["tools"] = tools
    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"

    # 一次首页可能要十几条摘要（每条一次调用）——别把网关打爆，排着来
    async with _GATE:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=_headers(), json=payload)
            if resp.status_code in (401, 403):
                new_key = await refresh_key()
                if new_key:
                    resp = await client.post(url, headers=_headers(), json=payload)
                else:
                    raise LLMError(
                        "LLM 凭证过期了（401）。去 console 换一枚 key，填进 .env 的 LLM_API_KEY 就能恢复。"
                    )
            resp.raise_for_status()
            return resp.json()


async def refresh_key() -> str | None:
    """用 refresh token 换新的 key。

    换不到就返回 None（页面退回规则路由）。
    换到就顺手写回 `.env`，免得容器重启后又用旧的。
    """
    if not (settings.llm_refresh_token and settings.llm_token_url):
        return None
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                settings.llm_token_url,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": settings.llm_refresh_token,
                    "client_id": settings.llm_client_id,
                },
            )
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:
        return None

    key = data.get("access_token")
    if not key:
        return None
    settings.llm_api_key = key
    updates = {"LLM_API_KEY": key}
    if data.get("refresh_token"):
        settings.llm_refresh_token = data["refresh_token"]
        updates["LLM_REFRESH_TOKEN"] = data["refresh_token"]
    save_to_env(updates)
    return key


def save_to_env(values: dict[str, str], path: Path | None = None) -> None:
    """把几行写回 `.env`（只动给定的键，其余原样保留）。"""
    target = path or (ROOT / ".env")
    if not target.exists():
        return
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return

    out: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in values.items():
        if key not in seen:
            out.append(f"{key}={value}")

    try:
        target.write_text("\n".join(out) + "\n", encoding="utf-8")
    except OSError:
        pass
