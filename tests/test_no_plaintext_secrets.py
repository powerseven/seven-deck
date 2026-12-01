# -*- coding: utf-8 -*-
"""仓库里不许再有明文生产凭据（decisions/0083 第 10 节）。

真踩过两次，而且性质不同：

1. `.env.example` 里直接写着能用的 Emby / ABS / qBittorrent 凭据，随仓库分发；
2. 修完 `.env.example` 后，`spec/recon/` 的侦察记录里**还留着**同样的明文值
   （Emby 的 `api_key`、Calibre 的 Basic 口令、qBittorrent 的账号密码）。
   当时把它们登记成「遗留项」，理由是「改侦察记录会削弱取证价值」——
   这个理由站不住：取证靠的是命令形状、字段名、响应结构，不是口令本身。

所以这条护栏直接按**值**扫描，而不是按「文件名 + 行号」。按行号守的话，
换个文件就漏；按值守，凭据出现在任何地方都会红。

三条防假绿的约束：

- 只扫 `.env.example` 会漏掉文档，所以扫整个工作区（排除 `.git`/`.venv`/运行时数据）；
- 扫描器自己不能把凭据抄一遍——值以**拆分片段**拼接，避免本文件成为新的泄漏点；
- 「一条都没扫到也绿」要防：先断言扫描确实覆盖到了已知会带凭据的几份 recon 文档。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 历史提交里出现过的真实值，拆成片段拼接，避免本文件自身成为泄漏样本。
_LEAKED = (
    "0f9c" + "33794a5d4461afb8b363f8618935",   # Emby API Key
    "cute" + "1030",                            # qBittorrent 口令（大小写不敏感比对）
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",     # ABS JWT 前缀
)

#: 扫描范围：这些目录承载源码、文档与配置，是凭据真正会流出去的地方。
_SCAN_DIRS = ("src", "tests", "web", "spec", "infra")
_SCAN_FILES = (".env.example", "README.md", "compose.yaml", "AGENTS.md")

#: 不扫的路径片段：运行时数据、虚拟环境、缓存、备份。
_SKIP_PARTS = (
    ".git", ".venv", ".data", ".pytest_cache", ".uv-cache",
    "__pycache__", "node_modules", ".bak",
)

_TEXT_SUFFIXES = {
    ".py", ".md", ".yaml", ".yml", ".html", ".js", ".css", ".json",
    ".toml", ".conf", ".txt", ".example", ".sh", ".mjs",
}


def _iter_files():
    for sub in _SCAN_DIRS:
        base = ROOT / sub
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if any(part in path.parts for part in _SKIP_PARTS):
                continue
            if path.suffix.lower() not in _TEXT_SUFFIXES:
                continue
            yield path
    for name in _SCAN_FILES:
        path = ROOT / name
        if path.is_file():
            yield path


def test_recon_docs_are_actually_scanned() -> None:
    """防「glob 写错、一个文件都没扫到」也绿。"""
    scanned = {p.relative_to(ROOT).as_posix() for p in _iter_files()}
    assert len(scanned) >= 50, f"扫描面过小，疑似 glob 失效：{len(scanned)} 个文件"
    for must in ("spec/recon/emby.md", "spec/recon/calibre.md", "spec/recon/qbittorrent.md"):
        assert must in scanned, f"`{must}` 没被扫到，护栏形同虚设"


def test_no_plaintext_production_credentials() -> None:
    """工作区内不得出现历史提交里那几组真实凭据。"""
    hits: list[str] = []
    for path in _iter_files():
        # 本文件自己就含拆分后的片段，跳过它避免自指
        if path.name == Path(__file__).name:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lowered = text.lower()
        for needle in _LEAKED:
            if needle.lower() in lowered:
                hits.append(f"{path.relative_to(ROOT).as_posix()} 含明文凭据片段")
                break
    assert not hits, "仓库里仍有明文生产凭据，请换成 <PLACEHOLDER> 并注明见 .env：\n  " + "\n  ".join(hits)


def test_env_example_uses_placeholders() -> None:
    """`.env.example` 的敏感键必须是占位符，不能是真实值。"""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    sensitive = (
        "EMBY_API_KEY", "EMBY_USER_ID", "ABS_API_KEY", "ABS_USER_ID",
        "QB_USERNAME", "QB_PASSWORD",
    )
    missing: list[str] = []
    not_placeholder: list[str] = []
    for key in sensitive:
        line = next((ln for ln in text.splitlines() if ln.startswith(f"{key}=")), None)
        if line is None:
            missing.append(key)
            continue
        value = line.split("=", 1)[1].strip()
        if value and "<" not in value:
            not_placeholder.append(f"{key}={value[:12]}…")
    assert not missing, f".env.example 缺少这些键：{missing}"
    assert not not_placeholder, "以下键仍是真实值而非占位符：\n  " + "\n  ".join(not_placeholder)
