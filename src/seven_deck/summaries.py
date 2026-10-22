"""给外网收藏配一句「这站是干嘛的」（decisions/0015）。

做法分两段：

1. **抓事实**：把那个站点的首页抓下来，取 `<title>` 与 `meta description`。
   这一步快、且是网站自己写的，不编。
2. **改写成一句人话**：有 LLM 就让模型用一句不超过 30 字的中文说明这站干什么；
   没配 LLM、模型出错、或超时——就退回第 1 步的原文（标题/描述）。

**只抓公网地址**：deck 在内网，如果让收藏夹能填内网网址，就会变成一个
「让外人用 deck 读你内网」的洞。所以这里拦掉回环/私网/链路本地/保留地址，
重定向每一跳都重新判。

结果缓存在 `.data/summaries.json`，默认 30 天；同一网址不重复抓、不重复烧 token。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .audit import data_dir
from .config import settings

_FILE = data_dir() / "summaries.json"

TTL = 30 * 24 * 3600
#: 抓失败的记录只留一小时——站点可能只是当时抽风，别把失败缓存一个月
ERROR_TTL = 3600
MAX_BYTES = 400_000
TIMEOUT = 8.0
MAX_REDIRECTS = 3

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_DESC_RE = re.compile(
    r"<meta[^>]+name=[\"']description[\"'][^>]+content=[\"'](.*?)[\"']", re.I | re.S
)
_DESC_ALT_RE = re.compile(
    r"<meta[^>]+content=[\"'](.*?)[\"'][^>]+name=[\"']description[\"']", re.I | re.S
)
_OG_DESC_RE = re.compile(
    r"<meta[^>]+property=[\"']og:description[\"'][^>]+content=[\"'](.*?)[\"']", re.I | re.S
)


def _load() -> dict[str, Any]:
    if not _FILE.exists():
        return {}
    try:
        raw = json.loads(_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, Any]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
    try:
        os.chmod(_FILE, 0o600)
    except OSError:  # noqa: BLE001
        pass


def _key(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


# ── 只准抓公网 ──────────────────────────────────────────────────────────

def _is_public_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def _host_is_public(host: str) -> bool:
    """域名解析出来的每一个 IP 都必须是公网地址。"""
    host = host.strip("[]")
    if not host:
        return False
    if host.lower() in ("localhost", "localhost.localdomain"):
        return False
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except OSError:
        return False
    ips = {info[4][0] for info in infos}
    if not ips:
        return False
    return all(_is_public_ip(ip) for ip in ips)


async def check_public(url: str) -> None:
    """这个网址准不准抓？准不准由「解析出来的 IP 是不是公网」说了算。

    收藏夹里的地址由人来填，deck 本身在内网——不拦的话就成了
    「让外人用 deck 读你内网」的洞。抛 ValueError 表示拒绝。
    """
    p = urlparse((url or "").strip())
    if p.scheme not in ("http", "https"):
        raise ValueError("只抓 http/https")
    if not await _host_is_public(p.hostname or ""):
        raise ValueError("这个地址在内网/保留段，不抓")


async def _check_url(url: str) -> None:
    await check_public(url)


# ── 抓页面取事实 ────────────────────────────────────────────────────────

def _extract(html: str) -> dict[str, str]:
    title = ""
    m = _TITLE_RE.search(html)
    if m:
        title = " ".join(m.group(1).split())[:200]
    desc = ""
    for pattern in (_DESC_RE, _OG_DESC_RE, _DESC_ALT_RE):
        m = pattern.search(html)
        if m:
            desc = " ".join(m.group(1).split())[:300]
            if desc:
                break
    return {"title": title, "description": desc}


async def _ipv4_endpoint(url: str) -> tuple[str, str, int]:
    """把网址换成「IPv4 地址 + 主机名」。

    为什么绕这一下：不少国内站有 AAAA 记录，但 NAS 这边没有 IPv6 出口——
    连接会卡在 IPv6 上直到超时（实测 ConnectTimeout：deepseek / kimi / 少数派之外
    的一批都栽在这）。所以自己解析出 IPv4，用 IP 连、但保留原主机名做 Host 与 SNI。
    """
    p = urlparse(url)
    host = p.hostname or ""
    port = p.port or (443 if p.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, port, socket.AF_INET, socket.SOCK_STREAM
        )
    except OSError:
        infos = []
    if not infos:
        return url, host, port
    ip = infos[0][4][0]
    netloc = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
    return f"{p.scheme}://{netloc}{p.path or '/'}" + (f"?{p.query}" if p.query else ""), host, port


async def _fetch_meta(url: str) -> dict[str, str]:
    """抓首页并取 title/description。重定向每一跳都重新判是不是公网。"""
    current = url
    # 先判地址再建连接：内网地址连连接都不该开
    await _check_url(current)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(TIMEOUT, connect=3.5),
        follow_redirects=False,
        verify=settings.verify_tls,
        headers={
            # 有些站（热榜类）会挡掉一看就是脚本的 UA；用个常规的
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await _check_url(current)
            target, host, _port = await _ipv4_endpoint(current)
            resp = await client.get(
                target,
                headers={"Host": host},
                # 用 IP 连但证书/SNI 仍按原域名（https 才需要）
                extensions={"sni_hostname": host} if target.startswith("https") else None,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location") or ""
                if not loc:
                    break
                current = urljoin(current, loc)
                continue
            if resp.status_code >= 400:
                raise ValueError(f"对方返回 HTTP {resp.status_code}")
            html = resp.text[:MAX_BYTES]
            return _extract(html)
    raise ValueError("重定向太多次")


# ── 模型改写 ────────────────────────────────────────────────────────────

_PROMPT = (
    "用一句不超过 30 字的中文，说明这个网站是做什么的。"
    "只输出这句话，不要解释、不要引号。\n"
    "网站名称：{name}\n网址：{url}\n页面标题：{title}\n页面描述：{desc}"
)


async def _rewrite(name: str, url: str, title: str, desc: str) -> str:
    """让模型把事实写成人话；失败就返回空串（调用方退回原文）。"""
    from . import llm

    if not llm.enabled():
        return ""
    try:
        resp = await llm.chat(
            [{"role": "user", "content": _PROMPT.format(name=name, url=url, title=title or "-", desc=desc or "-")}],
            None,
            timeout=25.0,
        )
    except Exception:  # noqa: BLE001 - 模型挂了就用原文，不影响页面
        return ""
    content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    content = " ".join(content.split()).strip()
    if not content or len(content) > 120:
        return ""
    return content


# ── 对外接口 ────────────────────────────────────────────────────────────

def cached(url: str) -> dict[str, Any] | None:
    """缓存里现成的摘要（没过期才算；抓失败的只留一小时）。"""
    row = _load().get(_key(url))
    if not isinstance(row, dict):
        return None
    ttl = ERROR_TTL if row.get("source") == "error" else TTL
    if time.time() - float(row.get("fetched_at") or 0) > ttl:
        return None
    return row


async def summarize(name: str, url: str, force: bool = False) -> dict[str, Any]:
    """给一个网址配摘要。返回 {summary, title, description, source, cached}。

    `source` 说明这句摘要哪来的：`llm`（模型写的）、`meta`（网站自己的描述）、
    `title`（只有标题）、`error`（抓不到，附原因）。
    """
    url = (url or "").strip()
    if not force:
        hit = cached(url)
        if hit:
            return {**hit, "cached": True}
    try:
        meta = await _fetch_meta(url)
    except Exception as exc:  # noqa: BLE001 - 抓不到就如实说抓不到
        row = {
            "summary": "",
            "title": "",
            "description": "",
            "source": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "fetched_at": time.time(),
        }
        _cache(url, row)
        return {**row, "cached": False}

    summary = await _rewrite(name, url, meta.get("title", ""), meta.get("description", ""))
    source = "llm"
    if not summary:
        summary = meta.get("description") or meta.get("title") or ""
        source = "meta" if meta.get("description") else "title"
    row = {
        "summary": summary[:120],
        "title": meta.get("title", ""),
        "description": meta.get("description", ""),
        "source": source,
        "fetched_at": time.time(),
    }
    _cache(url, row)
    return {**row, "cached": False}


def _cache(url: str, row: dict[str, Any]) -> None:
    data = _load()
    data[_key(url)] = row
    # 只留最近 200 条，防止文件无限长
    if len(data) > 200:
        keep = sorted(data.items(), key=lambda kv: float((kv[1] or {}).get("fetched_at") or 0))
        data = dict(keep[-200:])
    _save(data)
