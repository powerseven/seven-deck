// 统一 HTTP 入口。页面里除这里（以及 player 的 sendBeacon）不再有裸 fetch。
import { toast } from "./dom.js";

export class ApiError extends Error {
  constructor(status, code, hint, requestId, body) {
    super(hint || code || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code || "";
    this.hint = hint || "";
    this.requestId = requestId || "";
    this.body = body;
  }
}

export class UnauthorizedError extends ApiError {
  constructor(requestId, body) {
    super(401, "unauthorized", "登录已失效", requestId, body);
    this.name = "UnauthorizedError";
  }
}

let redirecting = false;

/** 只接受站内绝对路径；`//evil`、`http://` 一律退回 `/`。 */
function safeNext() {
  const path = `${location.pathname || "/"}${location.search || ""}${location.hash || ""}`;
  return /^\/(?!\/)/.test(path) ? path : "/";
}

function toLogin() {
  if (redirecting) return;
  redirecting = true;
  location.href = "/login?next=" + encodeURIComponent(safeNext());
}

function isStructuredBody(body) {
  if (!body || typeof body !== "object") return false;
  if (typeof FormData !== "undefined" && body instanceof FormData) return false;
  if (typeof Blob !== "undefined" && body instanceof Blob) return false;
  if (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) return false;
  if (typeof ArrayBuffer !== "undefined" && (body instanceof ArrayBuffer || ArrayBuffer.isView(body))) return false;
  return true;
}

async function readBody(response) {
  const type = response.headers && response.headers.get ? (response.headers.get("content-type") || "") : "";
  if (type.includes("application/json")) {
    try { return await response.json(); } catch (e) { return { _parseError: true }; }
  }
  try { return await response.json(); } catch (e) { return { _parseError: true }; }
}

/** 统一错误展示：兼容新信封、旧字符串与网络错误。 */
export function errText(err, fallback = "未知错误") {
  if (!err) return fallback;
  return err.hint || err.message || err.code || fallback;
}

function showError(err) {
  const msg = errText(err, `HTTP ${err.status}`);
  toast(msg, { tone: "bad", requestId: err.requestId, timeout: 4200 });
  console.error("[api]", err.status, err.code, err.requestId || "无请求 ID");
}

/**
 * api(path, {method, body, headers, signal, cache='no-store', raw=false, silent=false})
 * - credentials 固定 same-origin，/api 默认 no-store；
 * - 非 2xx 抛 ApiError；默认只弹一次 toast；401 跳登录且不弹 toast；
 * - raw:true 返回 Response（SSE/音频等流式场景）。
 */
export async function api(path, opts = {}) {
  const {
    method = "GET", body, headers = {}, signal, cache = "no-store", raw = false, silent = false,
  } = opts;
  const init = {
    method,
    credentials: "same-origin",
    cache,
    headers: { ...headers },
    signal,
  };
  if (body !== undefined && body !== null) {
    if (isStructuredBody(body)) {
      init.body = JSON.stringify(body);
      if (!init.headers["Content-Type"] && !init.headers["content-type"]) {
        init.headers["Content-Type"] = "application/json";
      }
    } else {
      init.body = body;
    }
  }

  let response;
  try {
    response = await fetch(path, init);
  } catch (e) {
    if (e && e.name === "AbortError") throw e;
    const err = new ApiError(0, "network", "连不上服务端", "", null);
    if (!silent) toast(err.message, { tone: "bad", timeout: 3500 });
    else console.error("[api] network", path);
    throw err;
  }

  const requestId = (response.headers && response.headers.get && response.headers.get("X-Request-Id")) || "";

  if (response.status === 401) {
    let data = null;
    try { data = await readBody(response); } catch (e) {}
    toLogin();
    throw new UnauthorizedError(requestId, data);
  }

  if (!response.ok) {
    let data = {};
    try { data = await readBody(response); } catch (e) {}
    if (data && data._parseError) {
      const err = new ApiError(response.status, "bad_json", "返回格式不对", requestId, null);
      if (!silent) showError(err); else console.error("[api]", err.code, requestId);
      throw err;
    }
    const detail = data && typeof data.error === "object" && data.error ? data.error : null;
    const rawError = data && typeof data.error === "string" ? data.error : "";
    const code = String((detail && detail.code) || rawError || data.code || "");
    const hint = String((detail && detail.message) || data.hint || rawError || data.message || "");
    const err = new ApiError(response.status, code, hint, requestId, data);
    if (!silent) showError(err);
    else console.error("[api]", err.status, err.code || "", requestId || "无请求 ID");
    throw err;
  }

  if (raw) return response;

  let data;
  try {
    data = await response.json();
  } catch (e) {
    const err = new ApiError(response.status, "bad_json", "返回格式不对", requestId, null);
    if (!silent) showError(err); else console.error("[api] bad_json", requestId || "无请求 ID");
    throw err;
  }
  return data;
}
