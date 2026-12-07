"""页面上的提问入口：把一句话变成工具调用。

这一版**不依赖 LLM**：用规则认出意图，直接调工具。配了 `LLM_API_KEY` 之后再谈自然语言。

三条规矩：

1. **写操作一定要人点头**：识别出写意图时，先只做预览，
   把「会变成什么样」摆出来，等页面回一个确认令牌才真的写。
2. **确认令牌一次性**：用过即废，10 分钟过期。
3. **只认得清楚的话**：认不出来就直说，别猜。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
import logging
from typing import Any
from urllib.parse import quote

from .audit import tail
from .config import settings
from .llm import LLMError
from .llm import chat as llm_chat
from .llm import enabled as llm_enabled
from .mcp_tools import build_mcp_server
from .probe import probe_health
from . import chatlog, reminders
from .adapters import hermes_agents, octop_chat
from .registry import health_targets, load_services
from .search import search_all
from .snapshot import get_snapshot
from .writes import (
    WriteError,
    mark_emby_favorite,
    mark_emby_watched,
    set_emby_progress,
    set_torrent_paused,
)

log = logging.getLogger("seven_deck.ask")

#: 统计问法：要走带工具的 LLM，不能当搜索，也不能交给没有数据的 agent
COUNT_HINTS = re.compile(r"(多少|几部|几集|几个|几条|几首|一共|总共|统计|数量)")

#: 这些问题需要 deck 自己的数据/工具，agent 拿不到，必须留给 deck（decisions/0037）
DATA_HINTS = re.compile(
    r"(多少|几部|几集|几个|几条|一共|总共|统计|进度|种子|在线|挂了|状态|空间|剩余|"
    r"看过|标记|收藏|日志|改过|最近|上次|库里|简介|简报|下载|片源|做种)"
)

PENDING_TTL = 600  # 10 分钟内可确认

#: 兼容旧引用；待确认令牌已落 `pending_confirms` 表，多进程共享。
_pending: dict[str, dict[str, Any]] = {}


def peek_pending(token: str) -> dict[str, Any] | None:
    """读一条待确认（不消耗），给诊断/测试/错用户校验用。"""
    from .repository import state as state_repo

    return state_repo.pending_peek(str(token))


# ── 待确认的写操作 ──────────────────────────────────────────────────────

def _store_pending(
    steps: list[dict[str, Any]],
    summary: str,
    user: str = "",
    binding: dict[str, str] | None = None,
) -> str:
    """存一组待确认的写步骤（decisions/0027）。

    单步就是长度 1 的链——确认、留痕、页面按钮全走同一条路，
    不用为「多步」再维护一套流程。
    """
    from .repository import state as state_repo

    token = uuid.uuid4().hex[:12]
    state_repo.pending_store(
        {
            "steps": steps,
            "summary": summary,
            "ts": time.time(),
            "user": user,
            "binding": dict(binding or {}),
            "ttl": PENDING_TTL,
        },
        token,
    )
    return token


def _store_chain(tokens: list[str], user: str = "", binding: dict[str, str] | None = None) -> str | None:
    """把模型这一轮点出的多个写操作合成一次确认（decisions/0027）。"""
    from .repository import state as state_repo

    merged = state_repo.pending_merge(tokens, user, binding, ttl=PENDING_TTL)
    if not merged:
        return None
    return _store_pending(
        merged["steps"],
        merged["summary"],
        user=user,
        binding=binding,
    )


def _merge_pending(tokens: list[str], user: str, binding: dict[str, str] | None) -> str | None:
    """模型一轮点出多个写操作 → 合成一个令牌，页面只出现一次「确认执行」（0027）。"""
    if not tokens:
        return None
    if len(tokens) == 1:
        return tokens[0]
    return _store_chain(tokens, user=user, binding=binding)


def _take_pending(token: str) -> dict[str, Any] | None:
    from .repository import state as state_repo

    return state_repo.pending_take(str(token))


# ── 意图识别 ────────────────────────────────────────────────────────────

NUM = r"(\d+(?:\.\d+)?)"


def _to_seconds(value: str, unit: str | None) -> float:
    v = float(value)
    if unit in ("分钟", "分"):
        return v * 60
    if unit in ("小时", "时"):
        return v * 3600
    return v


def _clean_target(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^(?:把|将|给|帮我|请)\s*", "", t)
    t = re.sub(r"^(?:的|那个|这个)\s*", "", t)
    return t.strip("「」\"'《》 　")


# ── 自然语言搜索的关键词 ────────────────────────────────────────────────
# 「关于二战的电影」整句丢给 Emby/Calibre 的 SearchTerm 永远搜不到；
# 这里只剥「关于/有没有/推荐…」和「电影/书/剧…」这类外壳，不切人名/专名（decisions/0096）。

_SEARCH_MEDIA_WORDS = (
    "电视剧", "有声读物", "有声书", "纪录片", "电影", "影片", "片子",
    "剧集", "漫画", "动画", "播客", "专辑", "小说", "音乐", "歌曲", "番剧",
    "书", "剧", "片", "歌", "番",
)
_SEARCH_LEAD = re.compile(
    r"^(?:请问|帮我|帮忙|麻烦|推荐|有没有|有木有|有无|关于|有关|讲述|讲的|说的|"
    r"描写|围绕|那部|这部|那本|这本|一部|一些|几个|好看的|经典的|高分|来点|来一部|给我|讲)\s*"
)
_SEARCH_TAIL = re.compile(r"(?:推荐|好看|经典|高分)$")
_SEARCH_SPLIT = re.compile(r"(?:风格的|题材的|类型的|类风格|类题材|那种|这种|、)")
_SEARCH_STOP = {"的", "了", "吗", "呢", "吧", "啊", "我", "你", "他", "它", "这", "那", "有", "没有"}


def _clean_search_piece(piece: str) -> str:
    """剥掉一段问法的外壳词；剩余不足两个字就不动，免得把专名切成单字。"""
    s = piece.strip(" 　，,。！!？?；;：:、")
    for _ in range(4):
        before = s
        s = _SEARCH_LEAD.sub("", s).strip()
        s = _SEARCH_TAIL.sub("", s).strip()
        s = re.sub(r"^(?:的|地|得)\s*", "", s)
        s = re.sub(r"\s*(?:的|地|得)$", "", s)
        for word in _SEARCH_MEDIA_WORDS:
            # 只剥后缀，且剥完至少还剩两个字：「书店」不能被剥成「店」
            if s.endswith(word) and len(s) - len(word) >= 2:
                s = s[: -len(word)].strip()
                break
        if s == before:
            break
    return s.strip(" 　")


def search_keywords(text: str) -> list[str]:
    """从自然问法里提取候选检索词，主关键词在前（decisions/0096）。

    保守原则：只按「风格的 / 那种 / 、」这类并列连接切开，不按单字或人名切。
    「赛博朋克风格的科幻电影」→ ["赛博朋克 科幻", "赛博朋克", "科幻"]；
    「关于二战的电影」→ ["二战"]。与整句相同的词不重复列出。
    """
    raw = (text or "").strip(" 　，,。！!？?；;：:")
    if not raw:
        return []
    pieces = [_clean_search_piece(p) for p in _SEARCH_SPLIT.split(raw)]
    pieces = [p for p in pieces if len(p) >= 2 and p not in _SEARCH_STOP]
    out: list[str] = []
    for p in pieces:
        if p != raw and p not in out:
            out.append(p)
    if len(out) > 1:
        combined = " ".join(out)
        if combined not in out:
            out.insert(0, combined)
    return out


# ── 自然语言搜索的媒体类型 ──────────────────────────────────────────────
# 「二战的电影」里的「电影」是类型限定：关键词「二战」要留着，类型也不能丢，
# 否则语义检索会把二战相关的播客/有声书也当成命中（decisions/0097）。

#: 类型词 → 内部类型。长的复合词必须排在短的前面（有声书 先于 书，电视剧 先于 剧）。
_SEARCH_TYPE_WORDS: tuple[tuple[str, str], ...] = (
    ("有声读物", "audio"),
    ("有声书", "audio"),
    ("播客", "audio"),
    ("音频", "audio"),
    ("电视剧", "video"),
    ("纪录片", "video"),
    ("电影", "video"),
    ("影片", "video"),
    ("片子", "video"),
    ("剧集", "video"),
    ("音乐剧", "music"),
    ("剧", "video"),
    ("电子书", "book"),
    ("小说", "book"),
    ("书", "book"),
    ("音乐", "music"),
    ("歌曲", "music"),
    ("专辑", "music"),
    ("歌", "music"),
)
_SEARCH_TYPE_RE = re.compile(
    "|".join(re.escape(word) for word, _ in sorted(_SEARCH_TYPE_WORDS, key=lambda x: -len(x[0])))
)
_SEARCH_TYPE_OF = dict(_SEARCH_TYPE_WORDS)

#: 每种类型能落到哪个库、允许哪种 SearchHit.kind（music 在 Emby 里是 Audio → audio）。
_SEARCH_TYPE_SPEC: dict[str, dict[str, Any]] = {
    "video": {"source": "emby", "kinds": ("video",), "label": "电影/剧集"},
    "book": {"source": "calibre", "kinds": ("book",), "label": "电子书"},
    "audio": {"source": "abs", "kinds": ("audio",), "label": "有声书/播客"},
    "music": {"source": "emby", "kinds": ("audio", "music"), "label": "音乐"},
}


def search_media_type(text: str) -> str | None:
    """从原句里认出要搜的媒体类型；没有类型词返回 None（维持跨库搜索）。

    同一句出现多个类型词时取**最后**一个：中文的中心词通常在后面
    （「小说改编的电影」是电影，「电影里的音乐」是音乐）。复合词按最长匹配。
    「听」只在没有任何类型名词时算音频提示；「好听」「听说」不算。
    """
    t = text or ""
    found: str | None = None
    for m in _SEARCH_TYPE_RE.finditer(t):
        word = m.group(0)
        start, end = m.span()
        # 单字「歌」在「诗歌」「歌手」「歌唱」里不是音乐类型
        if word == "歌" and (
            (start > 0 and t[start - 1] == "诗")
            or (end < len(t) and t[end] in "手唱词")
        ):
            continue
        found = _SEARCH_TYPE_OF[word]
    if found:
        return found
    if re.search(r"(?<!好)听(?!说|到|见|起来)", t):
        return "audio"
    return None


def _hit_type_label(hit: dict[str, Any]) -> str:
    """搜索结果在回复里的类型标签：和用户问的类型对得上（0097）。"""
    kind = str(hit.get("kind") or "")
    source = str(hit.get("source") or "")
    if kind == "audio":
        if source == "emby":
            return "音乐"
        return "播客" if hit.get("media_type") == "podcast" else "有声书"
    return {"video": "影音", "book": "电子书", "music": "音乐"}.get(kind, kind)


def _reply_open(target: str) -> dict[str, Any]:
    """「打开 X」（decisions/0047 勘误）：收藏里认得出就给启动页链接。

    /go 自己会把关（只放行外部 http(s)），这里只管名字匹配——
    精确名优先，其次子串；认不出就直说，不猜。
    """
    from . import bookmarks as bm

    t = (target or "").strip().lower()
    try:
        items = bm.builtin()
    except Exception:  # noqa: BLE001 - 收藏挂了这条就认不出，回实话
        items = []
    hit = None
    for b in items:
        if (b.get("name") or "").lower() == t:
            hit = b
            break
    if hit is None:
        for b in items:
            name = (b.get("name") or "").lower()
            url = (b.get("url") or "").lower()
            if t and (t in name or t in url):
                hit = b
                break
    if hit:
        link = f"/go?url={quote(hit['url'], safe='')}&name={quote(hit.get('name') or '', safe='')}"
        return {
            "ok": True,
            "kind": "open",
            "reply": (
                f"[打开 {hit['name']}]({link})\n\n"
                f"⏱ 5 秒后这条回复会自动打开 {hit['url']} —— 要扫码 / 验证码就先点「停住」，"
                "着急点链接立即开。"
            ),
            "pending": None,
        }
    return {
        "ok": True,
        "kind": "open",
        "reply": (
            f"收藏里没有叫「{target}」的站。说全名（比如「打开 DeepSeek」「打开 Kimi」），"
            "或者先把网址收藏进来（外网收藏的「+ 添加」）。"
        ),
        "pending": None,
    }


STACK_DRAFT_PROMPT = (
    "把用户的一句话诉求写成一份 Dockge 栈（docker compose）。只输出一个 JSON 对象，"
    "形如 {\"name\": \"栈名\", \"compose\": \"<YAML 文本>\"}，不要代码围栏、不要解释。\n"
    "规则：\n"
    "- name 只用小写字母、数字、横线，2-41 位，语义化（如 memos、uptime-kuma）；\n"
    "- compose 只写 services（不要 version 键）；每个服务给 image 与必要的 restart；\n"
    "- 端口一律用 ${PORT:-默认端口}:容器端口 形式，避免撞端口；\n"
    "- 密码/令牌/密钥一律写 ${ENV名} 占位，绝不把真实凭据写进 compose；\n"
    "- 需要持久化用命名卷（volumes:），不要写宿主绝对路径，除非用户明确给了；\n"
    "- 不要编造不存在的镜像；不确定就在对应行加 YAML 注释说明「镜像名待确认」。"
)


def _parse_stack_draft(content: str) -> dict[str, str] | None:
    """从模型回复里抠出 {name, compose}。认不出返回 None，不猜。"""
    s = str(content or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        obj = json.loads(s[i : j + 1])
    except Exception:  # noqa: BLE001
        return None
    name = str(obj.get("name") or "").strip().lower()
    compose = obj.get("compose")
    if not isinstance(compose, str) or not compose.strip():
        return None
    return {"name": name, "compose": compose.strip()}


async def _reply_add_stack(text: str, user_name: str = "") -> dict[str, Any]:
    """「加一个 X 容器」（decisions/0046 勘误）：起草 compose → 预览 → 人点头才落盘。

    两条路：用户直接贴了 compose（带 services:）就照用；否则让 LLM 起草。
    落盘之后仍然**不启动**——去 Dockge 面板点「启动」，那步是二次确认。
    """
    from . import mcp_tools
    from . import stacks

    compose = ""
    name = ""
    if "services:" in text:
        compose = text[text.index("services:") :].strip()
        m = re.search(r"(?:叫|名字是|命名为|栈名)[\s:：]*[「『\"]?([a-z0-9][a-z0-9-]{1,40})", text, re.IGNORECASE)
        name = m.group(1).lower() if m else ""
        if not name:
            return {
                "ok": True,
                "reply": "compose 收到了，还缺栈名：在话里带一句「叫 xxx」（小写字母/数字/横线，2-41 位）。",
                "pending": None,
            }
    else:
        if not llm_enabled():
            return {
                "ok": True,
                "reply": (
                    "没接 LLM，我起不了草。两个办法：把 compose 直接贴给我（带 services:）并说「叫 xxx」；"
                    "或者说「有哪些容器」看看现有的。"
                ),
                "pending": None,
            }
        try:
            resp = await llm_chat(
                [
                    {"role": "system", "content": STACK_DRAFT_PROMPT},
                    {"role": "user", "content": text},
                ]
            )
            content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        except Exception as exc:  # noqa: BLE001 - 模型挂了还能手贴 compose
            return {
                "ok": True,
                "reply": f"起草失败：{exc}\n直接把 compose 贴给我也能继续。",
                "pending": None,
            }
        draft = _parse_stack_draft(content)
        if not draft:
            return {
                "ok": True,
                "reply": "模型没给出可用的 compose（格式不对）。换个说法，或把 compose 贴给我。",
                "pending": None,
            }
        name, compose = draft["name"], draft["compose"]

    err = stacks.validate(name, compose)
    if err:
        return {"ok": True, "reply": f"这份草稿还不能落盘：{err}。改一下再来。", "pending": None}

    summary = f"新建栈「{name}」（compose {len(compose.encode('utf-8'))} 字节）"
    token = _store_pending(
        [{"tool": "add_stack", "args": {"name": name, "compose": compose}, "summary": summary}],
        summary,
        user=user_name,
    )
    preview = await mcp_tools.tool_add_stack(name, compose, apply=False, actor=user_name)
    head = (preview.get("after") or {}).get("compose_head") or compose
    return {
        "ok": True,
        "reply": (
            f"草稿好了：栈名「{name}」\n\n```yaml\n{compose if len(compose) < 1800 else head + '\\n…'}\n```\n\n"
            "确认后我落盘到 Dockge 栈目录（只新建，不碰已有栈）；启动还要去 Dockge 面板点「启动」。"
        ),
        "pending": token,
        "summary": summary,
    }


def parse_intent(text: str) -> dict[str, Any]:
    """把一句话认成一个意图。认不出就返回 kind=unknown，不猜。"""
    t = (text or "").strip()
    if not t:
        return {"kind": "empty"}

    # 提醒（decisions/0029）：先认这两句，别让「提醒」掉进别的模式
    if t in ("我的偏好", "你记得我什么", "我有什么偏好", "记不记得我"):
        return {"kind": "preferences", "text": t}
    if re.match(r"^(请|麻烦)?\s*(帮我)?\s*(记住|记一下|记下)", t) or "记住：" in t or "记住:" in t:
        return {"kind": "remember", "text": t}
    if t in ("新话题", "清空对话", "重新开始", "忘掉刚才"):
        return {"kind": "reset_chat", "text": t}
    if t in ("我的提醒", "提醒列表", "有哪些提醒", "还有什么提醒"):
        return {"kind": "reminders", "text": t}
    if t.startswith("提醒") or "提醒我" in t:
        return {"kind": "remind", "text": t}

    # 点歌（decisions/0041）：听/放/播 X → Emby 歌库匹配后直接进播放队列。
    # 这一意图不写任何外部状态，属于页面本地动作。
    m = re.match(
        r"^(?:帮我|请|麻烦)?\s*(?:播放|来|听|放|播)\s*(?:一?首|点|些|几首)?\s*(.+?)"
        r"(?:(?:这一?首)?歌|的音乐|音乐|的歌)?$",
        t,
    )
    if m:
        q = m.group(1).strip(" ，,。！!？?")
        if q and q not in ("什么", "吧", "一首歌", "音乐吧", "歌吧"):
            return {"kind": "play_music", "query": q}

    # 写：标记已看 / 未看
    m = re.search(
        r"(?:把|将|给|帮我)?\s*(.+?)\s*(?:标记为|标为|标成|设为|置为|标记)\s*(已看|看过|看完|未看|没看过)",
        t,
    )
    if m:
        state = m.group(2)
        return {
            "kind": "mark_watched",
            "target": _clean_target(m.group(1)),
            "watched": not any(w in state for w in ("未", "没")),
        }

    # 写：收藏 / 取消收藏（先看「收藏 X」这种动词在前的说法）
    m = re.match(r"^(取消|去掉|解除)?\s*收藏\s*(.+)$", t)
    if m:
        return {
            "kind": "mark_favorite",
            "target": _clean_target(m.group(2)),
            "favorite": m.group(1) is None,
        }
    m = re.search(r"(?:把|将|给|帮我)?\s*(.+?)\s*(取消|去掉|解除)?\s*收藏", t)
    if m:
        return {
            "kind": "mark_favorite",
            "target": _clean_target(m.group(1)),
            "favorite": m.group(2) is None,
        }

    # 写：把进度设到第几分钟
    m = re.search(
        r"(?:把|将|给|帮我)?\s*(.+?)\s*(?:的)?\s*(?:播放)?(?:进度|位置)?\s*(?:设|改|记|看)(?:到|成|为)\s*" + NUM + r"\s*(分钟|分|秒|小时|时)?",
        t,
    )
    if m:
        return {
            "kind": "set_progress",
            "target": _clean_target(m.group(1)),
            "seconds": _to_seconds(m.group(2), m.group(3)),
        }
    m = re.search(r"(?:把|将|给|帮我)?\s*(.+?)\s*看到第?\s*" + NUM + r"\s*(分钟|分|秒|小时|时)?", t)
    if m:
        return {
            "kind": "set_progress",
            "target": _clean_target(m.group(1)),
            "seconds": _to_seconds(m.group(2), m.group(3)),
        }

    # 写：暂停 / 恢复做种
    if "种子" in t or "torrent" in t.lower() or "做种" in t:
        m = re.search(r"(暂停|恢复)\s*(?:一下|下)?\s*(.*)$", t)
        if m:
            target = re.sub(r"(种子|torrent|做种)", "", m.group(2), flags=re.IGNORECASE)
            return {
                "kind": "torrent_pause",
                "target": _clean_target(target),
                "paused": m.group(1) == "暂停",
            }

    # 读：关键词 + 意图词
    if re.search(r"(简报|摘要|状态|情况|怎么样|怎么了|概览)", t):
        return {"kind": "brief"}
    if re.search(r"(继续|接着|上次|上回|在读|在看|在听|听到哪|看到哪|最近听过)", t):
        return {"kind": "resume"}
    if re.search(r"(服务|有哪些服务|能干什么|都有啥)", t):
        return {"kind": "services"}
    if re.search(r"(在线|健康|挂了|活着吗|正常吗|谁挂了|状态码)", t):
        return {"kind": "health"}
    if re.search(r"(改过|动过|日志|记录|动过什么)", t):
        return {"kind": "writes"}

    # 读：Dockge 栈清单（decisions/0046）——「有哪些容器在跑」这类
    if re.search(r"(栈|容器|dockge|docker|stack)", t, re.IGNORECASE) and re.search(
        r"(有(哪些|什么|那些)|列(出|一下)?|看看|清单|在跑|跑了|几个|踩|盘点)", t
    ):
        return {"kind": "stacks"}

    # 加容器（decisions/0046 勘误）：一句话起草 → 预览 → 确认落盘（启动仍在 Dockge）
    if re.search(r"(容器|栈|stack)", t, re.IGNORECASE) and re.search(
        r"(加|新建|部署|起|装|开)\s*(一个|个|新的|新)?", t
    ):
        return {"kind": "add_stack", "text": t}

    # 开外站（decisions/0047 勘误）：「打开 X」先问收藏，认得出给启动页链接
    m = re.match(r"^(?:打开|开一下|开个)\s*[「『]?(.{1,24}?)[」』]?$", t)
    if m and m.group(1).strip() not in ("它", "这个", "一下"):
        return {"kind": "open", "target": _clean_target(m.group(1))}

    # 读：搜索
    # 打头词触发（搜/找/查/有没有/有哪些…）；
    # 「找一部 4K 的 X / 来点片源」：找片源，不是库内搜索（decisions/0038）
    if re.search(r"(4k|2160p|1080p|720p|remux|蓝光|高清|片源|资源|做种)", t, re.I) and re.search(
        r"(找|搜|来|下|加)", t
    ):
        q = re.sub(
            r"(帮我|请|找一部|找部|找一下|找|搜一下|搜|来一部|来|下载|加|一部|的|片源|资源|"
            r"4k|2160p|1080p|720p|remux|蓝光|高清)",
            " ", t, flags=re.I,
        )
        q = re.sub(r"\s+", " ", q).strip(" ，,。！!？?")
        return {"kind": "download_search", "query": q or t}

    if "下载" in t or "片源" in t:
        # 「下载第 3 个」这种挑候选的说法，直接走确定性预览，别让模型猜
        pick = re.search(r"(?:下载|加|要|就)?\s*第\s*(\d+)\s*个", t)
        if pick and ("下载" in t or "加" in t or t.strip().startswith(("第", "就"))):
            return {"kind": "add_download", "index": int(pick.group(1))}
        return {"kind": "unknown", "text": t}

    # 「第 3 个 / 就第 3 个」：上一条是找片结果时，直接出预览
    m = re.fullmatch(r"\s*(?:就|要|选|下载|加)?\s*第\s*(\d+)\s*个\s*[。！!]?\s*", t)
    if m:
        return {"kind": "add_download", "index": int(m.group(1))}

    m = re.search(r"(?:搜|搜索|找|查|有没有|有木有|看看有|有哪些|哪些)\s*(.+)", t)
    if m:
        query = re.sub(r"^(?:一下|下|一|个)\s*", "", m.group(1).strip())
        # 「三体这本书」「黑客帝国那部电影」——把量词尾巴去掉，不然搜不到
        query = re.sub(r"(这本书|那本书|本书|这本|那本|这部电影|那部电影|这部|那部|的)$", "", query)
        query = query.strip("「」\"' 　")
        # 显式搜法仍先按用户原词搜；keywords 只在零命中后兜底（decisions/0096）
        return {
            "kind": "search",
            "query": query,
            "keywords": search_keywords(query),
            "media_type": search_media_type(t),
        }

    # 统计类（多少/几部/一共）不是搜索：交给带工具的 LLM 去数（decisions/0037）
    if COUNT_HINTS.search(t):
        return {"kind": "unknown", "text": t}

    # 没打头词但明显在问库里的内容（「赛博朋克风格的科幻电影」这种自然说法），
    # 也当搜索。写动词开头的不算——那些该让写意图或 LLM 接。
    if re.search(r"(电影|片子|片|剧|书|小说|有声|播客|专辑|漫画|音乐|番|纪录片)", t) and not re.match(
        r"^(?:把|将|给|帮我|取消|去掉|解除|暂停|恢复|刷新|绑定|提交|执行|收藏|加)", t
    ):
        # soft：自然问法。query 保留整句（语义搜索可能直接命中），
        # keywords 是剥掉外壳后的短词，整句零命中时再试（decisions/0096）。
        # media_type 是「电影/书/播客…」这类限定，检索层据此过滤（decisions/0097）。
        return {
            "kind": "search",
            "query": t.strip("？?。！ 　"),
            "soft": True,
            "keywords": search_keywords(t),
            "media_type": search_media_type(t),
        }

    return {"kind": "unknown", "text": t}


# ── 目标条目解析（写操作要拿到 id）──────────────────────────────────────

async def _resolve_emby_item(target: str) -> tuple[list[dict[str, Any]], str | None]:
    """按名字找 Emby 条目。返回 (候选, 错误说明)。"""
    query = target.strip()
    if not query:
        return [], "没说要看哪一条"
    result = await search_all(query, limit=5, source="emby")
    hits = [h for h in result["hits"] if h.get("kind") == "video"]
    if not hits:
        hits = result["hits"]
    if not hits:
        return [], f"没找到叫「{query}」的东西"
    return hits, None


# ── 各意图的执行 ────────────────────────────────────────────────────────

async def _reply_brief(binding: dict[str, str] | None = None) -> str:
    payload = await get_snapshot(binding=binding)
    b = payload["brief"]
    lines = [f"{b['headline']}。{b['lead']}"]
    for item in b["items"][:4]:
        lines.append(f"· {item['text']}")
    for d in b["degraded"]:
        lines.append(f"· {d['svc']} 连不上：{d['error'][:60]}")
    return "\n".join(lines)


async def _reply_resume(binding: dict[str, str] | None = None) -> str:
    payload = await get_snapshot(binding=binding)
    items = payload["resume"]
    if not items:
        return "现在没有停在半途的内容。"
    lines = []
    for r in items:
        pos = r.get("position_sec")
        if pos:
            where = f"{int(pos // 60)} 分 {int(pos % 60)} 秒处"
        else:
            where = "（这个服务不提供秒级进度）"
        lines.append(f"· {r['title']}（{r['subtitle']}）— {where}\n  {r['deep_link']}")
    return "\n".join(lines)


async def _resume_out(binding: dict[str, str] | None) -> tuple[str, list[dict[str, str]], dict | None]:
    """「继续」问法（decisions/0045）：文字照旧，但音频条目**直接给出播放载荷**——
    问「继续上次的」就是开播，和点歌（0041）同款；视频/书保留直达卡。
    """
    payload = await get_snapshot(binding=binding)
    items = payload.get("resume") or []
    if not items:
        return "现在没有停在半途的内容。", [], None
    lines = []
    cards: list[dict[str, str]] = []
    player_payload: dict | None = None
    for r in items:
        kind = r.get("kind")
        if r.get("position_sec"):
            where = f"{int(r['position_sec'] // 60)} 分 {int(r['position_sec'] % 60)} 秒处"
        else:
            where = "（这个服务不提供秒级进度）"
        lines.append(f"· {r['title']}({r['subtitle']})— {where}\n  {r['deep_link']}")
        cards.append({
            "title": r["title"],
            "subtitle": r.get("subtitle") or "",
            "deep_link": r.get("deep_link") or "",
            "image_url": r.get("image_url") or "",
            "kind": str(r.get("kind") or ""),
            "source": str(r.get("source") or ""),
            "source_label": _source_label(str(r.get("source") or "")),
        })
        if player_payload is None and kind == "audio":
            raw = r.get("raw_extra") or {}
            ref = str(raw.get("libraryItemId") if r.get("source") == "abs" else raw.get("id") or "")
            if ref:
                player_payload = {"items": [{
                    "src": r.get("source") or "emby", "ref": ref,
                    "ep": str(raw.get("episodeId") or ""),
                    "title": r.get("title") or "", "sub": r.get("subtitle") or "",
                    "pos": float(r.get("position_sec") or 0),
                }]}
    return "\n".join(lines), cards, player_payload


async def _reply_services() -> str:
    payload = await get_snapshot()
    groups: dict[str, list[str]] = {}
    for s in payload["services"]:
        if s["group"] == "外网":
            continue
        groups.setdefault(s["group"], []).append(s["name"])
    return "\n".join(f"· {g}：{'、'.join(names)}" for g, names in groups.items())


async def _reply_health() -> str:
    up = await probe_health(settings, health_targets())
    names = {c.id: c.name for c in load_services()}
    good = [names.get(k, k) for k, v in up.items() if v]
    bad = [names.get(k, k) for k, v in up.items() if not v]
    out = [f"在线 {len(good)} / {len(up)}"]
    if bad:
        out.append("不在线：" + "、".join(bad))
    return "\n".join(out)


async def _reply_writes() -> str:
    rows = tail(10)
    if not rows:
        return "还没有任何写操作记录。"
    return "\n".join(
        f"· {r['ts']} {r['tool']} {r['params']}" for r in reversed(rows)
    )


SOURCE_LABEL = {"emby": "Emby", "abs": "ABS", "calibre": "Calibre"}


def _source_label(source: str) -> str:
    return SOURCE_LABEL.get(str(source or ""), str(source or ""))


async def _reply_search_cards(
    query: str, keywords: list[str] | None = None, media_type: str | None = None
) -> tuple[str, list[dict[str, str]]]:
    """搜索回复：文字行照旧，另外给前端一份封面卡（0021）。

    卡片只带展示所需字段（title/subtitle/deep_link/image_url），无 id——
    页面上的对话不该成为写操作的取数路径（写工具的 id 走 MCP / 绑定面板）。

    自然问法（decisions/0096）：整句先搜一次；零命中再依次试剥出来的关键词，
    命中就返回。整句已经命中时不重复搜，省掉明显的浪费。

    类型限定（decisions/0097）：「二战的电影」不能拿二战播客凑数。有类型词时
    只搜对应的库（`source`），返回结果（含语义命中）再按 `kind` 过滤一遍；
    过滤后为空就如实说没搜到该类型，不拿别的类型充数。
    """
    spec = _SEARCH_TYPE_SPEC.get(str(media_type or ""))
    source = str(spec["source"]) if spec else None
    allowed: set[str] | None = set(spec["kinds"]) if spec else None
    type_label = str(spec["label"]) if spec else ""

    def _split(hits: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """按类型拆成 (要的, 其它)。source 也一起核对：WeKnora 命中同样要过这一关。"""
        kept: list[dict[str, Any]] = []
        rest: list[dict[str, Any]] = []
        for h in hits:
            if source and h.get("source") != source:
                rest.append(h)
            elif allowed is not None and h.get("kind") not in allowed:
                rest.append(h)
            else:
                kept.append(h)
        return kept, rest

    async def _search(q: str) -> dict[str, Any]:
        # 没有类型词时保持原调用形状（旧的 search_all 替身只认 query/limit）。
        if source:
            return await search_all(q, limit=8, source=source)
        return await search_all(q, limit=8)

    tried: list[str] = [(query or "").strip()]
    result = await _search(query)
    hits, other_hits = _split(result["hits"])
    if not hits:
        for kw in keywords or []:
            kw = (kw or "").strip()
            if not kw or any(kw.lower() == t.lower() for t in tried):
                continue
            tried.append(kw)
            result = await _search(kw)
            hits, others = _split(result["hits"])
            if hits:
                break
            if others:
                other_hits = others
    if not hits:
        errs = "；".join(e["error"] for e in (result.get("errors") or []) if e.get("error"))
        extra = [t for t in tried[1:] if t]
        tried_note = ("我也试过：" + "、".join(f"「{t}」" for t in extra) + "。") if extra else ""
        example = extra[0] if extra else "更短的关键词"
        typed_note = f"的{type_label}" if type_label else ""
        # 有同名的其它类型时只提一句，不输出错误的资源卡。
        other_note = ""
        if other_hits:
            names = "、".join(
                f"《{h['title']}》（{_hit_type_label(h)}）" for h in other_hits[:3]
            )
            other_note = f"库里倒是有别的类型：{names}；不是你要的{type_label}，就不列卡片了。"
        return (
            f"没搜到「{query}」{typed_note}。{tried_note}"
            f"换个关键词试试，或直接说「搜 {example}」。"
            + other_note
            + (f"（{errs}）" if errs else ""),
            [],
        )
    lines = []
    cards: list[dict[str, str]] = []
    for h in hits:
        kind = _hit_type_label(h)
        lines.append(f"· {h['title']}（{kind}｜{h['subtitle']}）\n  {h['deep_link']}")
        cards.append(
            {
                "title": h["title"],
                "subtitle": h["subtitle"] or "",
                "deep_link": h["deep_link"],
                "image_url": h.get("image_url") or "",
                # A1：标题、类型、来源、链接都要能从卡上读出来（decisions/0091）。
                "kind": str(h.get("kind") or ""),
                "source": str(h.get("source") or ""),
                "source_label": _source_label(str(h.get("source") or "")),
            }
        )
    return "\n".join(lines), cards


async def _preview_write(
    tool: str, args: dict[str, Any], summary: str,
    binding: dict[str, str] | None = None, actor: str = "",
) -> dict[str, Any]:
    """只做预览，并生成一次性确认令牌。带上「当前是谁」（写谁的应用账号）。"""
    emby_user = (binding or {}).get("emby") or None
    if tool == "mark_emby_watched":
        result = await mark_emby_watched(args["item_id"], args["watched"], apply=False, emby_user=emby_user, actor=actor)
    elif tool == "mark_emby_favorite":
        result = await mark_emby_favorite(args["item_id"], args["favorite"], apply=False, emby_user=emby_user, actor=actor)
    elif tool == "set_emby_progress":
        result = await set_emby_progress(args["item_id"], args["seconds"], apply=False, emby_user=emby_user, actor=actor)
    else:
        raise ValueError(f"未知的写操作：{tool}")
    token = _store_pending([{"tool": tool, "args": args, "summary": summary}], summary, user=actor, binding=binding)
    return {"preview": result, "pending": token, "summary": summary}


def _describe_result(result: dict[str, Any]) -> str:
    """一步写操作的结果说明：有 before/after 就用它，没有（如 add_stack）用 note/错误。"""
    if "before" in result and "after" in result:
        return _describe(result["before"], result["after"])
    if result.get("ok"):
        return str(result.get("note") or "完成")
    return f"没成功：{result.get('error') or '原因不明'}"


def _describe(before: dict[str, Any], after: dict[str, Any]) -> str:
    if "position_sec" in before:
        return f"播放位置：{before['position_sec']:.0f}s → {after['position_sec']:.0f}s"
    if "played" in before:
        return f"已看：{before['played']} → {after['played']}"
    if "favorite" in before:
        return f"收藏：{before['favorite']} → {after['favorite']}"
    return f"{before} → {after}"


# ── 对外接口 ────────────────────────────────────────────────────────────

HELP = (
    "我能听懂这些（用大白话说就行）：\n"
    "· 状态怎么样 / 今天的简报\n"
    "· 我上次看到哪了\n"
    "· 有哪些服务 / 谁挂了\n"
    "· 现在跑着哪些容器 / 有哪些栈\n"
    "· 我发布了哪些页面 / 把这段 HTML 发布出去\n"
    "· 加一个 memos 容器（我起草 compose → 预览 → 确认落盘，启动去 Dockge 面板点）\n"
    "· 搜一下 三体 / 找 黑客帝国\n"
    "· 10 分钟后提醒我 关火 / 明天 8:30 提醒我 交房租\n"
    "· 我的提醒\n"
    "· 把 黑客帝国 标记为已看（会先给你看预览，再等你点头）\n"
    "· 把 第2期 看到 40 分钟\n"
    "· 收藏 黑客帝国\n"
    "· 刚才改过什么\n"
    "· 听 一路向北 / 来点周杰伦（歌库点歌，打进页里直接播）\n"
    "· 找一部 4K 的星际穿越（列出片源；挑好后确认加入下载）\n"
    "· 记住 我不吃香菜 / 我的偏好（长期偏好归默认 agent 管）\n"
    "· 新话题（清掉刚才的对话记忆）"
)


async def ask(
    text: str,
    binding: dict[str, str] | None = None,
    user_name: str = "",
    engine: str = "auto",
) -> dict[str, Any]:
    """页面提问的总入口。

    **规则优先**：常见说法（状态/继续/搜索/标记已看…）直接走规则，0.2 秒就回；
    规则认不出的说法才交给 LLM（慢几秒，但自由）。
    LLM 挂了照样退回规则层，**页面永远有答案**。

    `binding` / `user_name`：当前登录的人绑定的应用账号和姓名，
    决定「他的进度」「写到他的账号」「留痕写谁的名字」。
    """
    intent = parse_intent(text)
    if intent["kind"] not in ("unknown", "empty"):
        result = await ask_rules(text, binding, user_name)
        result["kind"] = intent["kind"]   # 前端给答案长「下一步」芯片用（0045）
    else:
        result = None
        # 1) 开放问题先交给配置的 agent（decisions/0037）；失败一律往下退
        if engine in ("auto", "agent") and settings.ask_agent and not DATA_HINTS.search(text):
            try:
                result = await _ask_via_agent(text, user_name)
            except Exception as exc:  # noqa: BLE001 - agent 的任何毛病都不该卡住页面
                log.info("agent 回答失败，退回 LLM/规则：%s", exc)
                result = None
        # 2) 再交给 deck 自己的 LLM（带工具）
        if result is None and engine in ("auto", "deck") and llm_enabled():
            try:
                result = await ask_llm(text, binding, user_name)
            except LLMError as exc:
                fallback = await ask_rules(text, binding, user_name)
                result = {
                    "ok": True,
                    "reply": f"（AI 暂时用不了：{exc}）\n{fallback['reply']}",
                    "pending": fallback.get("pending"),
                }
            except Exception as exc:  # noqa: BLE001 - LLM 的任何毛病都不该影响页面
                fallback = await ask_rules(text, binding, user_name)
                result = {
                    "ok": True,
                    "reply": f"（AI 出了点问题：{type(exc).__name__}: {exc}）\n{fallback['reply']}",
                    "pending": fallback.get("pending"),
                }
        if result is None:
            result = await ask_rules(text, binding, user_name)

    _remember(user_name, text, result)
    return result


async def _ask_via_agent(text: str, user_name: str) -> dict[str, Any]:
    """把一句话交给配置的 agent（Octop 专家或 Hermes bot）。

    会话键稳定，所以它自己那份 thread / session 会接住上下文；
    deck 不再重复拼历史。返回结构统一成 `{reply, pending: None, via}`。
    """
    agent = settings.ask_agent
    key = f"deck:{user_name or 'anon'}:{agent}"
    source = octop_chat if agent.startswith("octop:") else hermes_agents
    prompt = text
    if agent.startswith("octop:"):
        prompt = f"背景：这是家庭 NAS 首页 七小站。用户问：{text}"
    parts: list[str] = []
    async for piece in source.chat_stream(agent, prompt, key):
        parts.append(piece)
    reply = "".join(parts).strip()
    if not reply:
        raise RuntimeError("agent 回了空内容")
    return {"ok": True, "reply": reply, "pending": None, "via": agent}


def _remember(user: str, question: str, result: dict[str, Any]) -> None:
    """记一问一答（decisions/0033）。写不进去不能影响回答。"""
    reply = str(result.get("reply") or "")
    if not reply:
        return
    try:
        chatlog.append(user, "user", question)
        chatlog.append(user, "assistant", reply)
    except Exception:  # noqa: BLE001
        pass


async def ask_rules(
    text: str, binding: dict[str, str] | None = None, user_name: str = ""
) -> dict[str, Any]:
    """规则路由：认意图 → 调工具。认不出就直说。"""
    intent = parse_intent(text)
    kind = intent["kind"]

    if kind == "empty":
        return {"ok": True, "reply": HELP, "pending": None}

    if kind == "unknown":
        return {"ok": True, "reply": f"没听懂「{intent['text']}」。\n\n{HELP}", "pending": None}

    if kind == "play_music":
        from . import mcp_tools

        try:
            out = await mcp_tools.tool_play_music(intent["query"])
        except Exception as exc:  # noqa: BLE001 - 歌库挂了就一句话说明，别拖垮页面
            return {"ok": True, "reply": f"点歌失败：{exc}", "pending": None}
        return {"ok": True, "reply": out.get("reply") or "没搜到。", "player": out.get("player"), "pending": None}

    if kind == "open":
        return _reply_open(intent["target"])
    if kind == "add_stack":
        return await _reply_add_stack(intent.get("text") or text, user_name)

    if kind == "brief":
        return {"ok": True, "reply": await _reply_brief(binding), "pending": None}
    if kind == "resume":
        reply, cards, player_payload = await _resume_out(binding)
        return {"ok": True, "reply": reply, "cards": cards, "player": player_payload, "pending": None}
    if kind == "services":
        return {"ok": True, "reply": await _reply_services(), "pending": None}
    if kind == "stacks":
        from . import mcp_tools

        out = await mcp_tools.tool_list_stacks()
        rows = out.get("stacks") or []
        if not rows:
            return {"ok": True, "reply": out.get("note") or "栈目录现在看不了（没挂上）。", "pending": None}
        lines = [f"Dockge 栈目录里有 {out.get('count')} 个栈："]
        for s in rows[:12]:
            svcs = "、".join(
                str((x.get("image") or "").split("/")[-1] or x.get("name"))
                for x in (s.get("services") or [])
            )
            lines.append(f"· {s['name']}：{svcs or '（没有服务定义）'}")
        if out.get("count") and out.get("count") > 12:
            lines.append(f"· …还有 {out['count'] - 12} 个没列出来")
        lines.append("")
        lines.append("要加新容器：把想要什么说清楚（或给我 compose 内容），我先出预览，确认后落盘——启动要去 Dockge 面板点。")
        return {"ok": True, "reply": "\n".join(lines), "pending": None}
    if kind == "health":
        return {"ok": True, "reply": await _reply_health(), "pending": None}
    if kind == "writes":
        return {"ok": True, "reply": await _reply_writes(), "pending": None}
    if kind == "search":
        reply, cards = await _reply_search_cards(
            intent["query"], intent.get("keywords"), intent.get("media_type")
        )
        # 「赛博朋克风格的科幻电影」这类自然问法，索引里没有 Gerne char 就地没救了，
        # 让 AI 用它自己的知识补一手——仅 soft 且整句+关键词都空时，代价只有 miss 那几秒
        if intent.get("soft") and llm_enabled() and reply.startswith("没搜到"):
            try:
                got = await ask_llm(text, binding, user_name)
                if got.get("ok") and got.get("reply") and not got.get("pending"):
                    reply += "\n\n—— 上面是库里直接的结果；AI 这样说：\n" + got["reply"]
            except Exception:  # noqa: BLE001 - AI 兜底挂了不影响搜索答复
                pass
        return {"ok": True, "reply": reply, "pending": None, "cards": cards}

    # ── 写意图：先解析目标，再只做预览 ──
    if kind in ("mark_watched", "mark_favorite", "set_progress"):
        hits, err = await _resolve_emby_item(intent["target"])
        if err:
            return {"ok": True, "reply": err + "\n\n" + HELP, "pending": None}
        if len(hits) > 1:
            lines = ["找到好几条，说清楚是哪一条："]
            for h in hits:
                lines.append(f"· {h['title']}（{h['subtitle']}）")
            lines.append("可以带上年份或更多字，比如「把 黑客帝国3 标记为已看」。")
            return {"ok": True, "reply": "\n".join(lines), "pending": None}

        hit = hits[0]
        item_id = hit.get("id") or ""
        if not item_id:
            return {"ok": True, "reply": "这条没有可写的 id，先别动它。", "pending": None}

        if kind == "mark_watched":
            tool, args = "mark_emby_watched", {"item_id": item_id, "watched": intent["watched"]}
            summary = f"把《{hit['title']}》标记为{'已看' if intent['watched'] else '未看'}"
        elif kind == "mark_favorite":
            tool, args = "mark_emby_favorite", {"item_id": item_id, "favorite": intent["favorite"]}
            summary = f"{'收藏' if intent['favorite'] else '取消收藏'}《{hit['title']}》"
        else:
            tool, args = "set_emby_progress", {"item_id": item_id, "seconds": intent["seconds"]}
            summary = f"把《{hit['title']}》的进度设到 {intent['seconds']:.0f} 秒"

        out = await _preview_write(tool, args, summary, binding=binding, actor=user_name)
        preview = out["preview"]
        reply = f"{summary}\n{_describe(preview['before'], preview['after'])}\n\n确认要改吗？"
        return {"ok": True, "reply": reply, "pending": out["pending"], "summary": summary}

    if kind == "torrent_pause":
        from .adapters.qbittorrent import QBittorrentAdapter

        adapter = QBittorrentAdapter(settings)
        # 允许用种子名的一部分来找
        rows = await _find_torrents(adapter, intent["target"])
        if not rows:
            return {"ok": True, "reply": f"没找到叫「{intent['target']}」的种子。", "pending": None}
        if len(rows) > 1:
            lines = ["找到好几个种子，说清楚是哪个："]
            for t in rows[:6]:
                lines.append(f"· {t['name']}")
            return {"ok": True, "reply": "\n".join(lines), "pending": None}
        row = rows[0]
        result = await _preview_torrent(row["hash"], intent["paused"])
        summary = f"{'暂停' if intent['paused'] else '恢复'}种子《{row['name']}》"
        token = _store_pending(
            [{"tool": "set_torrent_paused", "args": {"torrent_hash": row["hash"], "paused": intent["paused"]}, "summary": summary}],
            summary,
            user=user_name,
        )
        reply = f"{'暂停' if intent['paused'] else '恢复'}种子《{row['name']}》\n状态：{result['before']['state']} → {result['after']['state']}\n\n确认要改吗？"
        return {"ok": True, "reply": reply, "pending": token}

    if intent["kind"] in ("remember", "preferences"):
        agent = settings.default_agent
        if not agent or not hermes_agents.allowed(agent):
            return {
                "ok": True,
                "reply": "还没有指定管长期偏好的 agent（`DEFAULT_AGENT`）。"
                "先在 `.env` 里填一个 bot 名字（比如 plato），偏好就记在它自己的记忆里。",
                "pending": None,
            }
        who = user_name or "用户"
        try:
            if intent["kind"] == "remember":
                body = re.sub(
                    r"^(请|麻烦)?\s*(帮我)?\s*(记住|记一下|记下)\s*[：:，,]?\s*", "", text
                ).strip()
                if not body:
                    return {"ok": True, "reply": "记住什么？把要记的事说完整。", "pending": None}
                hint = (
                    f"这是家庭成员「{who}」的长期偏好。请用记忆工具写入，"
                    f"条目里注明是「{who}」的偏好，不要覆盖或混入别人的。"
                )
                reply = await hermes_agents.chat_once(
                    agent, f"{hint}\n{body}", f"deck:{who}:memory"
                )
                return {"ok": True, "reply": f"记下了（{agent}）：\n{reply[:400]}", "pending": None}
            reply = await hermes_agents.chat_once(
                agent,
                f"只列成员「{who}」的长期偏好（来自你的 USER.md / MEMORY.md），一条一行；"
                "没有就说没有。不要提别人的偏好。",
                f"deck:{who}:memory",
            )
            return {"ok": True, "reply": reply[:800] or "它没回话。", "pending": None}
        except hermes_agents.AgentError as exc:
            return {"ok": True, "reply": f"记忆先放不下：{exc}", "pending": None}
        except Exception as exc:  # noqa: BLE001 - agent 挂了也不能让页面卡住
            return {"ok": True, "reply": f"记忆服务没回话（{type(exc).__name__}）", "pending": None}

    if intent["kind"] == "reset_chat":
        chatlog.clear(user_name)
        return {"ok": True, "reply": "好，之前聊的我不记着了。想问什么？", "pending": None}

    if intent["kind"] == "download_search":
        from . import mcp_tools

        try:
            found = await mcp_tools.tool_search_downloads(intent["query"], limit=8, actor=user_name)
        except Exception as exc:  # noqa: BLE001
            return {"ok": True, "reply": f"搜不了：{exc}", "pending": None}
        if not found.get("ok"):
            return {"ok": True, "reply": f"搜不了：{found.get('error') or '原因不明'}", "pending": None}
        rows = found.get("candidates") or []
        if not rows:
            return {"ok": True, "reply": f"没搜到「{intent['query']}」的片源。换个名字试试。", "pending": None}
        lines = [f"「{intent['query']}」找到 {len(rows)} 个片源：", ""]
        lines.append("| # | 标题 | 体积 | 做种 | 站点 |")
        lines.append("|---|---|---|---|---|")
        for r in rows:
            free = " · 免费" if r.get("free") else ""
            lines.append(
                f"| {r['index']} | {str(r['title'])[:46]} | {r['size_gb']} GB | "
                f"{r['seeders']} | {r['site']}{free} |"
            )
        lines.append("")
        lines.append("说「第 N 个」我就出一份预览，你在页面上点确认才会真的加。")
        return {"ok": True, "reply": "\n".join(lines), "pending": None}

    if intent["kind"] == "add_download":
        from . import mcp_tools

        try:
            preview = await mcp_tools.tool_add_download(intent["index"], apply=False, actor=user_name)
        except Exception as exc:  # noqa: BLE001 - 没有搜索缓存/没绑凭据都要说清楚
            return {"ok": True, "reply": f"加不了：{exc}", "pending": None}
        if not preview.get("ok") or not preview.get("after"):
            return {"ok": True, "reply": f"加不了：{preview.get('error') or '没有可用的候选'}", "pending": None}
        after = preview.get("after") or {}
        summary = f"加入下载：{after.get('标题', '')}"
        token = _store_pending(
            [{"tool": "add_download", "args": {"index": intent["index"]}, "summary": summary}],
            summary, user=user_name,
        )
        lines = [f"准备好了：{after.get('标题', '')}"]
        lines.append(f"体积 {after.get('体积', '?')}｜站点 {after.get('站点', '?')}｜做种 {after.get('做种', '?')}")
        lines.append("")
        lines.append("确认要加进下载器吗？")
        return {"ok": True, "reply": "\n".join(lines), "pending": token}

    if intent["kind"] == "remind":
        got = reminders.parse_when(text)
        if not got:
            return {
                "ok": True,
                "reply": "什么时候提醒？常见说法：「10 分钟后」「明天 8:30」「今晚 9 点」。",
                "pending": None,
            }
        rest, due = got
        rest = re.sub(r"^提醒我?\s*", "", rest).strip(" ：:，,。")
        if not rest:
            return {"ok": True, "reply": "提醒我做什么？再说一句。", "pending": None}
        try:
            row = reminders.add(rest, due, user=user_name)
        except ValueError as exc:
            return {"ok": True, "reply": str(exc), "pending": None}
        return {
            "ok": True,
            "reply": f"好，{reminders.fmt_due(str(row['due']))} 提醒你：{rest}。\n到点会出现在铃铛里。",
            "pending": None,
        }

    if intent["kind"] == "reminders":
        rows = reminders.pending(user_name)
        if not rows:
            return {"ok": True, "reply": "没有待触发的提醒。说「10 分钟后提醒我…」就能加一条。", "pending": None}
        lines = ["待触发的提醒："]
        for r in rows[:10]:
            lines.append(f"· {reminders.fmt_due(str(r.get('due') or ''))}　{r['text']}")
        return {"ok": True, "reply": "\n".join(lines), "pending": None}

    return {"ok": True, "reply": HELP, "pending": None}


async def _find_torrents(adapter, keyword: str) -> list[dict[str, Any]]:
    """按名字找种子（读操作）。"""
    from .adapters.base import make_client

    st = settings
    key = keyword.strip()
    if not key:
        return []
    try:
        async with make_client(st) as client:
            await adapter._login(client)
            resp = await client.get(f"{st.qb_url}/api/v2/torrents/info")
            resp.raise_for_status()
            rows = resp.json()
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    hits = [r for r in rows if key.lower() in (r.get("name") or "").lower()]
    if not hits and len(key) == 40:  # 直接给了 hash
        hits = [r for r in rows if r.get("hash") == key]
    return [
        {"hash": r.get("hash"), "name": r.get("name"), "state": r.get("state")}
        for r in hits[:8]
    ]


async def _preview_torrent(torrent_hash: str, paused: bool) -> dict[str, Any]:
    return await set_torrent_paused(torrent_hash, paused, apply=False)


async def confirm(token: str, user_name: str = "") -> dict[str, Any]:
    """执行一条待确认的写操作。令牌一次性，而且**谁发起谁确认**。"""
    item = peek_pending(token)
    if not item:
        return {"ok": False, "reply": "这个确认已经过期或用过了，重新说一句吧。"}
    if item.get("user") and user_name and item["user"] != user_name:
        # 错用户不消耗令牌：只有发起人点头才生效。
        return {
            "ok": False,
            "error": "forbidden",
            "reply": f"这条操作是「{item['user']}」发起的，只有他能确认。让他自己点头，或者重新说一遍。",
        }
    item = _take_pending(token)
    if not item:
        return {"ok": False, "reply": "这个确认已经过期或用过了，重新说一句吧。"}

    steps = item.get("steps") or []
    binding = item.get("binding") or {}
    chain_id = uuid.uuid4().hex[:8]
    done: list[tuple[int, str, dict[str, Any]]] = []

    for idx, step in enumerate(steps, 1):
        try:
            result = await _apply_step(
                step["tool"], step["args"], binding, item.get("user", ""), chain_id, idx
            )
        except WriteError as exc:
            return {"ok": False, "reply": _chain_failure(done, idx, step.get("summary", ""), str(exc)), "pending": None}
        except Exception as exc:  # noqa: BLE001 - 一步炸了要如实说，别假装整链成功
            return {
                "ok": False,
                "reply": _chain_failure(done, idx, step.get("summary", ""), f"{type(exc).__name__}: {exc}"),
                "pending": None,
            }
        if isinstance(result, dict) and result.get("ok") is False:
            # 工具自己报告失败（如 add_stack 重名拒绝）：整链算失败，不能报「改好了」
            return {
                "ok": False,
                "reply": _chain_failure(done, idx, step.get("summary", ""), str(result.get("error") or "没成功")),
                "pending": None,
            }
        done.append((idx, step.get("summary", step["tool"]), result))

    if len(done) == 1:
        idx, summary, result = done[0]
        reply = f"改好了：{summary}\n{_describe_result(result)}"
    else:
        lines = [f"{i}. {s}\n   {_describe_result(r)}" for i, s, r in done]
        reply = f"{len(done)} 步都改好了：\n" + "\n".join(lines)

    return {"ok": True, "reply": reply, "pending": None}


async def _apply_step(
    tool: str,
    args: dict[str, Any],
    binding: dict[str, str],
    actor: str,
    chain: str,
    step: int,
) -> dict[str, Any]:
    """真的执行一步写操作（只在 confirm 里调用）。"""
    emby_user = (binding or {}).get("emby") or None
    if tool == "add_download":
        from . import mcp_tools

        return await mcp_tools.tool_add_download(int(args.get("index") or 0), apply=True, actor=actor)

    if tool == "add_stack":
        from . import mcp_tools

        return await mcp_tools.tool_add_stack(
            str(args.get("name") or ""), str(args.get("compose") or ""), apply=True, actor=actor
        )

    if tool == "publish_page":
        from . import mcp_tools

        return await mcp_tools.tool_publish_page(
            str(args.get("html") or ""), title=str(args.get("title") or ""),
            slug=str(args.get("slug") or ""), public=bool(args.get("public")),
            apply=True, actor=actor,
        )

    if tool == "mark_emby_watched":
        return await mark_emby_watched(
            args["item_id"], args["watched"], apply=True,
            emby_user=emby_user, actor=actor, chain=chain, step=step,
        )
    if tool == "mark_emby_favorite":
        return await mark_emby_favorite(
            args["item_id"], args["favorite"], apply=True,
            emby_user=emby_user, actor=actor, chain=chain, step=step,
        )
    if tool == "set_emby_progress":
        return await set_emby_progress(
            args["item_id"], args["seconds"], apply=True,
            emby_user=emby_user, actor=actor, chain=chain, step=step,
        )
    if tool == "add_download":
        return f"把第 {args.get('index')} 个候选加入下载"
    if tool == "set_torrent_paused":
        return await set_torrent_paused(
            args["torrent_hash"], args["paused"], apply=True,
            actor=actor, chain=chain, step=step,
        )
    raise ValueError(f"未知的写操作：{tool}")


def _chain_failure(done: list[tuple[int, str, dict[str, Any]]], failed_at: int, summary: str, error: str) -> str:
    """链断了要说清：哪几步已经生效、哪步失败、后面还做没做。"""
    parts = [f"做到第 {failed_at} 步停下了：「{summary}」没成功——{error}"]
    if done:
        parts.append("已经生效的：")
        parts.extend(f"· {s}（{_describe(r['before'], r['after'])}）" for _, s, r in done)
    parts.append("后面的步骤没有执行。修好问题重新说一遍就行。")
    return "\n".join(parts)


# ── LLM 那一路 ──────────────────────────────────────────────────────────

LLM_SYSTEM = """\
你是 NAS 驾驶舱 七小站 的助手。用户用中文问这台 NAS 的事。

规则：
- 事实只能来自工具。工具没说的，别编；不确定就说不确定。
- 用户用自然语言问「有没有 / 推荐 / 关于…」时，调 search_library 前先把问句
  浓缩成短关键词（「关于二战的电影」→「二战」，「赛博朋克风格的科幻电影」→
  「赛博朋克 科幻」），**不要把整句当 SearchTerm**。没命中就如实说没找到，
  并建议换个关键词；命中时把结果里的真实链接写进回答。
- 回答简短，用中文，别写小作文。答案里带上能直接点开的链接。
- 有多项数据（多于两条、可比）时用 Markdown 表格列，表头写清楚单位；单条结论直接说，
  不要为了凑格式硬做表，也不要编造数据填表。
- 要改东西（标记已看、收藏、设进度、暂停种子）时，调用写工具后**只会拿到预览**。
  这时要告诉用户「会变成什么样」，并让用户在页面上点「确认执行」——你不能自己确认。
- 用户说「听/放一首歌、来点某歌手的歌」时：调 play_music（直接进页内
  播放队列开播，本地动作、不用预览）。想看歌单本身可先调 search_music。
- 用户说「找片 / 下载某部片」时：先调 search_downloads 列候选（带序号和体积/做种），
  等用户挑；用户确认某一号后调 add_download（默认只预览，页面点确认才真的加）。
- 用户说「X 分钟后 / 明天 8 点 提醒我…」时，先把相对时间换算成带 +08:00 的
  ISO 时间，再调 add_reminder；换算不出来（没说清时间）就直接问，别猜。
- 一次最多调 3 个工具，别循环。要改好几样东西时，把写工具**一次都点出来**：
  页面会把它们合成一次预览、一次确认，用户点头后按顺序一起执行。

可用工具：get_brief（今日简报）、list_resume（继续卡）、search_library（跨库搜索，
结果里的 id 是写工具要用的）、list_services（服务清单）、list_stacks（Dockge 栈：
现在有哪些容器/栈、里面是什么镜像）、check_health（谁在线）、
recent_writes（改动日志）、search_music（搜歌）、play_music（点歌开播，本地动作
不用确认），以及写工具（set_emby_progress / mark_emby_watched /
mark_emby_favorite / set_torrent_paused / add_stack——add_stack 落一份
**新**容器的 compose，已有栈一律不改不删）。
"""

WRITE_TOOLS = {
    "add_download",
    "set_emby_progress",
    "mark_emby_watched",
    "mark_emby_favorite",
    "set_torrent_paused",
    "sync_library_index",
    "add_stack",
    "publish_page",
}


def _openai_tools(tools: list[Any]) -> list[dict[str, Any]]:
    """MCP 的工具说明转成 OpenAI 的 function 格式（同一份定义，两种协议）。"""
    out: list[dict[str, Any]] = []
    for t in tools:
        schema = getattr(t, "input_schema", None) or {"type": "object", "properties": {}}
        out.append(
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": schema,
                },
            }
        )
    return out


def _write_summary(tool: str, args: dict[str, Any], preview: dict[str, Any]) -> str:
    item = preview.get("item") or {}
    name = item.get("name") or args.get("item_id") or ""
    if tool == "mark_emby_watched":
        return f"把《{name}》标记为{'已看' if args.get('watched') else '未看'}"
    if tool == "mark_emby_favorite":
        return f"{'收藏' if args.get('favorite') else '取消收藏'}《{name}》"
    if tool == "set_emby_progress":
        return f"把《{name}》的播放位置设到 {float(args.get('position_sec', 0)):.0f} 秒"
    if tool == "add_download":
        return f"把第 {args.get('index')} 个候选加入下载"
    if tool == "set_torrent_paused":
        return f"{'暂停' if args.get('paused') else '恢复'}种子 {args.get('torrent_hash', '')[:12]}"
    if tool == "add_stack":
        return f"新建栈「{args.get('name', '')}」"
    if tool == "publish_page":
        return f"发布页面「{args.get('title') or args.get('slug') or '未命名'}」"
    return tool


async def _run_tool(
    server: Any, name: str, args: dict[str, Any],
    binding: dict[str, str] | None = None, actor: str = "",
) -> tuple[dict[str, Any], str | None]:
    """跑一个工具。写工具**只做预览**，并生成待确认令牌（谁发起、记谁的名字）。

    实现直接调 mcp_tools 的模块层函数——MCP 协议入口和页面走的是同一份代码，
    只是页面上多传了「当前是谁」，让读的是他的进度、写的是他的账号。
    """
    from . import mcp_tools

    if name == "add_download":
        preview = await mcp_tools.tool_add_download(
            int(args.get("index") or 0), apply=False, actor=actor
        )
        summary = f"加入下载：第 {args.get('index')} 个候选"
        token = _store_pending(
            [{"tool": name, "args": {"index": int(args.get("index") or 0)}, "summary": summary}],
            summary, user=actor, binding=binding,
        )
        result = dict(preview)
        result["note"] = "这只是预览。请用户在页面上点「确认执行」，才会真的加进下载器。"
        return result, token

    if name in WRITE_TOOLS:
        forced = dict(args)
        forced["apply"] = False
        if name == "set_emby_progress":
            forced.setdefault("position_sec", 0)
            preview = await mcp_tools.tool_set_emby_progress(
                str(forced.get("item_id", "")), float(forced["position_sec"]),
                apply=False, binding=binding, actor=actor,
            )
        elif name == "mark_emby_watched":
            preview = await mcp_tools.tool_mark_emby_watched(
                str(forced.get("item_id", "")), bool(forced.get("watched")),
                apply=False, binding=binding, actor=actor,
            )
        elif name == "mark_emby_favorite":
            preview = await mcp_tools.tool_mark_emby_favorite(
                str(forced.get("item_id", "")), bool(forced.get("favorite")),
                apply=False, binding=binding, actor=actor,
            )
        elif name == "publish_page":
            preview = await mcp_tools.tool_publish_page(
                str(forced.get("html", "")), title=str(forced.get("title", "")),
                slug=str(forced.get("slug", "")), public=bool(forced.get("public")),
                apply=False, actor=actor,
            )
        elif name == "add_stack":
            preview = await mcp_tools.tool_add_stack(
                str(forced.get("name", "")), str(forced.get("compose", "")),
                apply=False, actor=actor,
            )
        else:
            preview = await mcp_tools.tool_set_torrent_paused(
                str(forced.get("torrent_hash", "")), bool(forced.get("paused")),
                apply=False, actor=actor,
            )
        summary = _write_summary(name, forced, preview)
        token = _store_pending([{"tool": name, "args": forced, "summary": summary}], summary, user=actor, binding=binding)
        result = dict(preview)
        result["note"] = "这只是预览。请用户在页面上点「确认执行」，才会真的写入。"
        return result, token

    # 读工具：按名字分派到同一份实现
    if name == "get_brief":
        return await mcp_tools.tool_get_brief(force_refresh=bool(args.get("force_refresh")), binding=binding), None
    if name in ("list_resume", "get_resume"):
        return await mcp_tools.tool_list_resume(force_refresh=bool(args.get("force_refresh")), binding=binding), None
    if name == "get_deck":
        return await mcp_tools.tool_get_deck(force_refresh=bool(args.get("force_refresh")), binding=binding), None
    if name == "list_services":
        return await mcp_tools.tool_list_services(group=args.get("group")), None
    if name == "list_stacks":
        return await mcp_tools.tool_list_stacks(), None
    if name == "list_pages":
        return await mcp_tools.tool_list_pages(), None
    if name == "check_health":
        return await mcp_tools.tool_check_health(), None
    if name == "search_library":
        return (
            await mcp_tools.tool_search_library(
                str(args.get("query", "")),
                limit=int(args.get("limit", 10) or 10),
                source=args.get("source"),
            ),
            None,
        )
    if name == "search_downloads":
        return await mcp_tools.tool_search_downloads(
            str(args.get("query", "")), limit=int(args.get("limit", 8) or 8), actor=actor
        ), None
    if name == "search_music":
        return await mcp_tools.tool_search_music(
            str(args.get("query", "")), limit=int(args.get("limit", 12) or 12)
        ), None
    if name == "play_music":
        return await mcp_tools.tool_play_music(str(args.get("query", ""))), None

    if name == "add_reminder":
        return await mcp_tools.tool_add_reminder(
            str(args.get("text", "")), str(args.get("due", "")), actor=actor
        ), None
    if name in ("list_reminders",):
        return await mcp_tools.tool_list_reminders(actor=actor), None
    if name == "recent_writes":
        return await mcp_tools.tool_recent_writes(limit=int(args.get("limit", 20) or 20)), None

    return {"ok": False, "error": f"未知的工具：{name}"}, None


async def ask_llm(
    text: str, binding: dict[str, str] | None = None, user_name: str = ""
) -> dict[str, Any]:
    """让模型自己决定调哪些工具。写操作仍然要人点头。"""
    server = build_mcp_server()
    tools = _openai_tools(await server.list_tools())
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": LLM_SYSTEM},
        *chatlog.recent(user_name),  # 追问能接上（decisions/0033）
        {"role": "user", "content": text},
    ]
    pending_tokens: list[str] = []
    cards: list[dict[str, str]] = []

    for _ in range(4):
        resp = await llm_chat(messages, tools)
        msg = (resp.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            reply = (msg.get("content") or "").strip()
            pending = _merge_pending(pending_tokens, user_name, binding)
            out = {"ok": True, "reply": reply or "（没回话）", "pending": pending}
            if cards:
                out["cards"] = cards  # 模型点过 search_library 就带上封面卡（0021）
            return out

        messages.append(
            {
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": calls,
            }
        )

        def _args(call: dict[str, Any]) -> dict[str, Any]:
            raw = (call.get("function") or {}).get("arguments") or "{}"
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                return {}
            return value if isinstance(value, dict) else {}

        # 模型一次可能点好几个工具，并发跑，别一个一个等
        results = await asyncio.gather(
            *(
                _run_tool(
                    server,
                    (call.get("function") or {}).get("name") or "",
                    _args(call),
                    binding=binding,
                    actor=user_name,
                )
                for call in calls
            )
        )
        for call, (result, token) in zip(calls, results):
            if token:
                pending_tokens.append(token)
            # 模型调了搜索就攒下封面卡（0021）：hits 的字典已是展示形状，
            # 只取展示四字段，不带 id——页面上的卡不该成为写操作取数路径
            name = (call.get("function") or {}).get("name") or ""
            if name == "search_library" and isinstance(result, dict):
                cards = [
                    {
                        "title": h.get("title") or "",
                        "subtitle": h.get("subtitle") or "",
                        "deep_link": h.get("deep_link") or "",
                        "image_url": h.get("image_url") or "",
                    }
                    for h in (result.get("hits") or [])[:8]
                    if isinstance(h, dict) and h.get("title")
                ]
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "content": json.dumps(result, ensure_ascii=False)[:4000],
                }
            )

    return {"ok": True, "reply": "（转太多轮了，先到这儿）", "pending": pending}
