"""可观测性基础：request_id、JSON 日志与脱敏（decisions/0084）。

三条纪律：

1. **访问日志只记 path，不记 query / 请求头 / 请求体**。凭据不能因为
   「排查方便」被顺手写进日志。
2. **所有消息都过同一个脱敏器**，包括异常栈。脱敏器自己坏了时输出固定
   占位，绝不回退原文。
3. request_id 是纯 ASGI 中间件，包住 `send`，所以 4xx/5xx、静态文件、
   流式和未处理异常合成的 500 都带同一个 `X-Request-Id`。
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import quote, quote_plus

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-Id"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

current_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "seven_deck_request_id", default=None
)

#: 已知密钥精确值（内存，不落盘、不打印）。长度 <8 的不登记，避免把
#: 常见短词（例如密码 "x"）替换得到处都是。
_SECRETS: set[str] = set()
_SECRETS_LOCK = threading.Lock()

_RESERVED_FIELDS = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "message",
    "module",
    "msecs",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "request_id",
    "stack_info",
    "taskName",
    "thread",
    "threadName",
}

#: 敏感键名。除了逐个枚举，还按“键名包含 token/password/secret/cookie/session”
#: 覆盖 accessToken、csrf_token、deck_session 这类变体，避免漏项。
_SENSITIVE_KEY = (
    r"(?:authorization|proxy-authorization|x-api-key|set-cookie|cookies?|"
    r"access[_-]?tokens?|refresh[_-]?tokens?|id[_-]?tokens?|csrf[_-]?tokens?|"
    r"api[_-]?keys?|apikeys?|client[_-]?secrets?|secret[_-]?keys?|"
    r"credentials?|passwords?|passwds?|pwd|secrets?|tokens?|"
    r"deck[_-]?sessions?|sessions?(?:[_-]?(?:id|key|token))?s?)"
)

#: 值可能是 JSON 双引号、Python repr 单引号、带反斜杠的转义 JSON，或裸值。
#: 引号内部允许转义字符，避免 `"CAN\"ARY"` 这种值只吃掉一半又漏出后半段。
_QUOTED_VALUE = r"""\\*"(?:\\.|[^"\\])*\\*"|\\*'(?:\\.|[^'\\])*\\*'"""

_HEADER_RE = re.compile(
    r"(?im)\b(?P<header_q>(?:\\*[\"'])?)"
    r"(?P<header_name>authorization|proxy-authorization|cookie|set-cookie|x-api-key)"
    r"\b(?P=header_q)\s*[:=]\s*"
    r"(?P<header_value>" + _QUOTED_VALUE + r"|[^\r\n]*)"
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
#: 只匹配“敏感键 + 分隔符”，值的结束位置由 `_value_end` 按括号/引号配对计算。
#: 用正则近似值（`[^\s&,;)}]+`）会把 `{"token": {"access_token": "..."}}`
#: 的内层凭据残留下来，这是 0084 明确禁止的失败模式。
_KEY_HEAD_RE = re.compile(
    r"(?i)(?P<kv_q>(?:\\*[\"'])?)\b(?P<kv_key>" + _SENSITIVE_KEY + r")\b"
    r"(?P=kv_q)\s*[:=]\s*"
)
_QUOTED_AT_RE = re.compile(_QUOTED_VALUE)
#: 裸值一直吃到空白或结构闭合符；逗号/分号算值的一部分，避免
#: `password=abc,def` 只脱敏前半段、把 `def` 留在日志里。
_BARE_AT_RE = re.compile(r"[^\s&)}\]]+")
#: 裸值后遇到下一个 `key=` / `key:` 才停；否则空格后的词也算同一个值。
#: 这样 `password=abc def` 不会把 `def` 留在日志里，而 `password=abc status=200`
#: 仍能保留后面的诊断字段。
_ASSIGNMENT_AT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_.-]{0,40}\s*[:=]")
_QUERY_RE = re.compile(r"([?&][^=&\s\"'<>]+)=([^&\s\"'<>]+)")
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")


def _quoted_placeholder(value: str) -> str:
    """保留值的引号形态，只替换引号里的内容。

    JSON 里替换成 `"***"`，Python repr 里替换成 `'***'`，转义 JSON 里替换成
    `\"***\"`。这样日志仍是可解析的结构，而不是被整行抹掉。
    """
    quoted = re.match(r'^(\\*)(["\'])', value)
    if quoted is None:
        return "***"
    prefix, quote = quoted.groups()
    return f"{prefix}{quote}***{prefix}{quote}"


def _replace_match_value(match: re.Match[str], group: str) -> str:
    value = match.group(group)
    whole = match.group(0)
    start = match.start(group) - match.start()
    end = match.end(group) - match.start()
    return f"{whole[:start]}{_quoted_placeholder(value)}{whole[end:]}"


def _skip_quoted(text: str, start: int) -> int:
    """跳过一段引号字符串，返回闭合引号之后的下标。

    同时支持普通 JSON（`"..."`）与「整段被转义的 JSON」（`\\"..."`）。
    后者在日志里很常见：上游 body 先被 `json.dumps` 再拼进异常消息。
    """
    n = len(text)
    if start >= n:
        return start
    i = start
    prefix = ""
    if text[i] == "\\" and i + 1 < n and text[i + 1] in "\"'":
        prefix = "\\"
        quote = text[i + 1]
        i += 2
    elif text[i] in "\"'":
        quote = text[i]
        i += 1
    else:
        return start
    while i < n:
        if text[i] == "\\":
            run_start = i
            while i < n and text[i] == "\\":
                i += 1
            run = i - run_start
            if i < n and text[i] == quote:
                if prefix == "" and run % 2 == 0:
                    return i + 1
                if prefix and run == 1:
                    return i + 1
                i += 1
            continue
        if text[i] == quote and not prefix:
            return i + 1
        i += 1
    return n


def _balanced_end(text: str, start: int) -> int:
    """从 `{` / `[` 起做括号配对，把整个结构化值算作一个值。

    遇到不配对的结构就吃到文本末尾：宁可多脱敏，也不能把内层凭据留在日志里。
    """
    pairs = {"{": "}", "[": "]"}
    stack = [pairs[text[start]]]
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch in "\"'" or (ch == "\\" and i + 1 < len(text) and text[i + 1] in "\"'"):
            nxt = _skip_quoted(text, i)
            if nxt > i:
                i = nxt
                continue
        if ch in "{[":
            stack.append(pairs[ch])
        elif ch in "}]":
            if ch != stack[-1]:
                return len(text)
            stack.pop()
            if not stack:
                return i + 1
        i += 1
    return len(text)


def _value_end(text: str, start: int) -> int:
    """敏感键之后的值的结束位置：结构化值按括号配对，其余按引号/裸值。"""
    if start >= len(text):
        return start
    if text[start] in "{[":
        return _balanced_end(text, start)
    quoted = _QUOTED_AT_RE.match(text, start)
    if quoted is not None:
        return quoted.end()
    bare = _BARE_AT_RE.match(text, start)
    if bare is not None:
        end = bare.end()
        # 裸值可能含空格（密码/口令），继续吃到下一个 key=value 或结构闭合符。
        while end < len(text):
            j = end
            while j < len(text) and text[j] in " \t":
                j += 1
            if j >= len(text) or text[j] in "&)}]":
                break
            if _ASSIGNMENT_AT_RE.match(text, j):
                break
            while j < len(text) and text[j] not in " \t&)}]":
                j += 1
            end = j
        return end
    return start


def _redact_sensitive_key_values(text: str) -> str:
    """按键脱敏，并对对象/数组值整体脱敏（含嵌套与复数键名）。

    旧实现用单 token 正则近似值，`{"token": {"access_token": "..."}}` 会把
    外层键与内层键一起吃掉一半，内层凭据反而漏出。这里改成「先找键头，
    再按括号配对定位值尾」，结构化值无论多深都只替换成一个 `***`。
    """
    pieces: list[str] = []
    pos = 0
    for match in _KEY_HEAD_RE.finditer(text):
        if match.start() < pos:
            continue
        start = match.end()
        end = _value_end(text, start)
        if end <= start:
            continue
        pieces.append(text[pos:start])
        pieces.append(_quoted_placeholder(text[start:end]))
        pos = end
    if not pieces:
        return text
    pieces.append(text[pos:])
    return "".join(pieces)


def register_secret(value: str | None) -> None:
    """登记一个已知密钥值。只保存值本身，不记录来源，避免日志反过来泄密。"""
    if not isinstance(value, str):
        return
    value = value.strip()
    if len(value) < 8:
        return
    with _SECRETS_LOCK:
        _SECRETS.add(value)
        # URL 里可能是编码后的形态；两种常见编码都登记。
        _SECRETS.add(quote(value, safe=""))
        _SECRETS.add(quote_plus(value, safe=""))


def clear_secrets() -> None:
    """测试隔离用。生产不会调用。"""
    with _SECRETS_LOCK:
        _SECRETS.clear()


def register_settings_secrets(settings: object) -> None:
    """把 Settings 里的敏感字段登记为精确替换值（只读属性，不改配置）。"""
    try:
        attrs = vars(settings)
    except TypeError:
        return
    for name, value in attrs.items():
        lowered = name.lower()
        if not isinstance(value, str):
            continue
        if (
            "token" in lowered
            or "password" in lowered
            or "passwd" in lowered
            or "secret" in lowered
            or lowered.endswith("_key")
            or lowered.endswith("_pass")
        ):
            register_secret(value)


def redact_text(text: str) -> str:
    """对一段文本按固定顺序脱敏。失败时由调用方负责 fail-safe。"""
    if not isinstance(text, str):
        text = str(text)

    # 1. 已知密钥精确替换（最长优先，避免一个密钥是另一个的前缀）。
    with _SECRETS_LOCK:
        known = sorted(_SECRETS, key=len, reverse=True)
    for secret in known:
        if secret:
            text = text.replace(secret, "***")

    # 2. 头 / Authorization / Cookie / X-Api-Key。头值吃到行尾，避免
    #    `Authorization: Bearer abc def` 只脱敏第一个词；JSON 形态则保留引号。
    text = _HEADER_RE.sub(lambda m: _replace_match_value(m, "header_value"), text)
    text = _AUTH_SCHEME_RE.sub(lambda m: f"{m.group(1)} ***", text)

    # 3. token=... / `"password": "..."` / `{'token': '...'}` 这类键值。
    #    对象/数组值按键做括号配对后整体替换，嵌套凭据不会残留。
    text = _redact_sensitive_key_values(text)

    # 4. URL 查询串：只保留键，值一律替换（访问日志本来就不记 query）。
    text = _QUERY_RE.sub(lambda m: f"{m.group(1)}=***", text)

    # 5. URL 里的 userinfo。公开接口也不该带账号密码。
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}***@", text)
    return text


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _safe_dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _fail_safe_record() -> str:
    return _safe_dumps(
        {
            "ts": _now_iso(),
            "level": "ERROR",
            "logger": "seven_deck.logging",
            "message": "log_redaction_failed",
            "request_id": current_request_id.get(),
        }
    )


class JsonFormatter(logging.Formatter):
    """一行一个 JSON。消息与异常栈都脱敏；格式化失败时丢弃原消息。"""

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003 - logging 接口名
        try:
            out: dict = {
                "ts": _now_iso(),
                "level": record.levelname,
                "logger": record.name,
                "message": redact_text(record.getMessage()),
                "request_id": getattr(record, "request_id", None)
                or current_request_id.get(),
            }
            if record.exc_info:
                out["exception"] = redact_text(self.formatException(record.exc_info))
            elif getattr(record, "exc_text", None):
                out["exception"] = redact_text(str(record.exc_text))

            # 允许访问日志带标量 extra；复杂对象一律不序列化，避免把请求对象
            # 或凭据容器打进日志。
            for key, value in record.__dict__.items():
                if key in _RESERVED_FIELDS or key.startswith("_"):
                    continue
                if isinstance(value, str):
                    out[key] = redact_text(value)
                elif isinstance(value, (int, float, bool)) or value is None:
                    out[key] = value
            return _safe_dumps(out)
        except Exception:  # noqa: BLE001 - 绝不能回退原文
            return _fail_safe_record()


class TextFormatter(logging.Formatter):
    """紧急排障回退格式。**仍走同一个脱敏器**，不是脱敏豁免。

    `text` 不是验收路径，但回退时也要能按 request_id 串请求，并把访问日志
    的关键字段带出来，否则排障只能猜。
    """

    _ACCESS_FIELDS = (
        "event",
        "method",
        "path",
        "status",
        "duration_ms",
        "user_id",
        "request_id_rejected",
        "error",
    )

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003 - logging 接口名
        try:
            request_id = getattr(record, "request_id", None) or current_request_id.get()
            fields = [
                f"{key}={redact_text(str(value))}"
                for key in self._ACCESS_FIELDS
                if (value := getattr(record, key, None)) is not None
            ]
            line = (
                f"{_now_iso()} {record.levelname} {record.name} "
                f"request_id={request_id or '-'} "
                f"{' '.join(fields)} {redact_text(record.getMessage())}"
            )
            if record.exc_info:
                line += "\n" + redact_text(self.formatException(record.exc_info))
            return line
        except Exception:  # noqa: BLE001 - 绝不能回退原文
            return "log_redaction_failed"


_LOG_CONFIGURED = False


def setup_logging(force: bool = False) -> None:
    """幂等安装根 logger。`force` 只给测试重装用。"""
    global _LOG_CONFIGURED
    if _LOG_CONFIGURED and not force:
        return

    invalid: list[str] = []
    level_name = (os.getenv("DECK_LOG_LEVEL", "INFO") or "INFO").strip().upper()
    if level_name not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        invalid.append(f"DECK_LOG_LEVEL={level_name!r} 非法，回退 INFO")
        level_name = "INFO"
    log_format = (os.getenv("DECK_LOG_FORMAT", "json") or "json").strip().lower()
    if log_format not in {"json", "text"}:
        invalid.append(f"DECK_LOG_FORMAT={log_format!r} 非法，回退 json")
        log_format = "json"

    root = logging.getLogger()
    root.setLevel(getattr(logging, level_name))
    for handler in list(root.handlers):
        if getattr(handler, "_seven_deck_handler", False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stdout)
    handler._seven_deck_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if log_format == "json" else TextFormatter())
    root.addHandler(handler)

    # 由 RequestIdMiddleware 统一输出访问日志，避免同一请求两条明文。
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True

    _LOG_CONFIGURED = True
    if invalid:
        logging.getLogger("seven_deck.logging").warning("; ".join(invalid))


def log_access(
    *,
    request_id: str,
    method: str,
    path: str,
    status: int,
    duration_ms: int,
    user_id: str | None,
    error: str | None = None,
    request_id_rejected: bool = False,
) -> None:
    """固定字段的访问日志。`path` 只接受 scope["path"]，调用方不得拼 query。"""
    extra = {
        "event": "http_request",
        "request_id": request_id,
        "method": method,
        "path": path,
        "status": int(status),
        "duration_ms": int(duration_ms),
        "user_id": user_id,
        "request_id_rejected": bool(request_id_rejected),
    }
    if error:
        extra["error"] = error
    logging.getLogger("seven_deck.access").info("http_request", extra=extra)


class RequestIdMiddleware:
    """生成/透传 X-Request-Id，并在响应结束后写一行 JSON 访问日志。

    不使用 `BaseHTTPMiddleware`：它会缓冲流式响应，而且异常路径容易丢响应头。
    """

    def __init__(self, app: ASGIApp, user_id_resolver=None) -> None:
        self.app = app
        self.user_id_resolver = user_id_resolver

    def _incoming_id(self, scope: Scope) -> tuple[str, bool]:
        values = [
            value
            for key, value in (scope.get("headers") or [])
            if key.lower() == b"x-request-id"
        ]
        if len(values) == 1:
            try:
                candidate = values[0].decode("latin-1")
            except Exception:  # noqa: BLE001
                return uuid.uuid4().hex, True
            if _VALID_REQUEST_ID.fullmatch(candidate):
                return candidate, False
            return uuid.uuid4().hex, True
        if len(values) > 1:
            return uuid.uuid4().hex, True
        return uuid.uuid4().hex, False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id, _rejected = self._incoming_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        token = current_request_id.set(request_id)

        if scope.get("type") == "websocket":
            try:
                await self.app(scope, receive, send)
            finally:
                current_request_id.reset(token)
            return

        started_at = time.perf_counter()
        status = 500
        started = False
        logged = False
        error_name: str | None = None

        def emit() -> None:
            nonlocal logged
            if logged:
                return
            logged = True
            user_id = None
            try:
                state = scope.get("state") or {}
                user_id = state.get("user_id")
                if user_id is None and self.user_id_resolver is not None:
                    user_id = self.user_id_resolver(scope)
            except Exception:  # noqa: BLE001 - 记日志不能反过来 500
                user_id = None
            log_access(
                request_id=request_id,
                method=str(scope.get("method") or ""),
                path=str(scope.get("path") or ""),
                status=status,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
                user_id=str(user_id) if user_id else None,
                error=error_name,
                request_id_rejected=_rejected,
            )

        async def _send(message: Message) -> None:
            nonlocal status, started, error_name
            kind = message.get("type")
            if kind == "http.response.start":
                started = True
                status = int(message.get("status") or 500)
                if _VALID_REQUEST_ID.fullmatch(request_id):
                    headers = MutableHeaders(scope=message)
                    if REQUEST_ID_HEADER in headers:
                        del headers[REQUEST_ID_HEADER]
                    headers[REQUEST_ID_HEADER] = request_id
                await send(message)
                return
            if kind == "http.response.body":
                # 流式响应的第一帧就记，不能等整个流结束；非流式在末帧记。
                if message.get("more_body"):
                    emit()
                await send(message)
                if not message.get("more_body"):
                    emit()
                return
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception as exc:  # noqa: BLE001 - 兜底 500 必须带响应头
            error_name = type(exc).__name__
            # 未处理异常必须留下异常栈；formatter 会对 message 与 exception 统一脱敏。
            # 放在异常分支里显式 exc_info：不同级别的 logger 都走同一个 JSON 出口。
            logging.getLogger("seven_deck.access").error(
                "http_request_failed",
                extra={"request_id": request_id, "error": error_name},
                exc_info=True,
            )
            if started:
                # 响应已开始，改不了状态码；交给 ASGI 收尾。
                emit()
                raise
            response = JSONResponse(
                {"ok": False, "error": "internal_server_error"}, status_code=500
            )
            await response(scope, receive, _send)
        finally:
            emit()
            current_request_id.reset(token)
