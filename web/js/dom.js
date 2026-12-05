// 公共 DOM / 交互原语。这里不 import 任何业务模块，避免循环依赖。
// esc()/jsq() 的语义是 decisions/0055 的契约，一字不改。

export const $ = (id) => document.getElementById(id);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
// 内联事件属性里的 JS 串参数专用（历史契约，保留给未来例外）。去掉内联 onclick 后
// 页面没有调用点，但 0055 的测试仍要求它存在且顺序正确：先 JS 转义，最后过 esc。
export const jsq = (t) => esc(String(t ?? "").replace(/\\/g, "\\\\").replace(/'/g, "\\'").replace(/\r/g, "\\r").replace(/\n/g, "\\n"));

let toastTimer = null;

/** 单条 toast；requestId 只显示前 8 位，完整值放 title / dataset。 */
export function toast(message, { tone = "info", requestId = "", timeout = 2600 } = {}) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = String(message ?? "");
  el.className = "toast on" + (tone === "warn" ? " warn" : tone === "bad" ? " bad" : "");
  el.dataset.requestId = requestId || "";
  if (requestId) {
    const rid = document.createElement("span");
    rid.className = "rid";
    rid.textContent = String(requestId).slice(0, 8);
    rid.title = requestId;
    rid.addEventListener("click", () => {
      try { navigator.clipboard.writeText(requestId); } catch (e) { /* 无剪贴板就算了 */ }
    });
    el.appendChild(rid);
  }
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = null;
  if (timeout > 0) {
    toastTimer = setTimeout(() => {
      el.classList.remove("on");
      el.textContent = "";
      el.dataset.requestId = "";
    }, timeout);
  }
}

const modalStack = [];
let confirmResolver = null;

export function openModal(id, { onClose = null } = {}) {
  const el = document.getElementById(id);
  if (!el) return;
  if (!el.classList.contains("on")) {
    el.classList.add("on");
    el._deckReturnFocus = document.activeElement;
    modalStack.push({ id, onClose });
    const focus = el.querySelector("[autofocus]") || el.querySelector("input,select,textarea,button,a[href]");
    if (focus && focus.focus) setTimeout(() => { try { focus.focus(); } catch (e) {} }, 0);
  }
}

export function closeModal(id) {
  const el = document.getElementById(id);
  if (!el || !el.classList.contains("on")) return;
  el.classList.remove("on");
  const i = modalStack.map((m) => m.id).lastIndexOf(id);
  const entry = i >= 0 ? modalStack.splice(i, 1)[0] : null;
  if (entry && typeof entry.onClose === "function") entry.onClose();
  const back = el._deckReturnFocus;
  if (back && back.focus) { try { back.focus(); } catch (e) {} }
  delete el._deckReturnFocus;
}

/** 统一确认框（Promise<boolean>）；默认焦点在「算了」。 */
export function confirmDialog({ title = "确认", message = "", okText = "确定", cancelText = "算了", danger = false } = {}) {
  const ov = document.getElementById("confirmOv");
  if (!ov) return Promise.resolve(false);
  const t = document.getElementById("confirmTitle");
  const m = document.getElementById("confirmMsg");
  const ok = document.getElementById("confirmOk");
  const no = document.getElementById("confirmCancel");
  if (t) t.textContent = title;
  if (m) m.textContent = message;
  if (ok) {
    ok.textContent = okText;
    ok.className = "btn ok";
    ok.style.color = danger ? "var(--bad)" : "";
  }
  if (no) no.textContent = cancelText;
  if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); }
  openModal("confirmOv", { onClose: () => finishConfirm(false) });
  if (no && no.focus) setTimeout(() => { try { no.focus(); } catch (e) {} }, 0);
  return new Promise((resolve) => { confirmResolver = resolve; });
}

function finishConfirm(value) {
  const r = confirmResolver;
  confirmResolver = null;
  if (r) r(value);
}

/** 加载更多按钮/状态，不内联事件。 */
export function pager({ loaded = 0, total = 0, hasMore = false, label = "加载更多", action = "pager:more" } = {}) {
  if (!hasMore) return "";
  return `<div style="padding:10px 2px;text-align:center"><button class="btn" data-action="${esc(action)}" style="font-size:12px;padding:6px 16px">${esc(label)}（${loaded}/${total}）</button></div>`;
}

export const actions = {
  "ui:close": (el, ev) => {
    const id = el.classList.contains("ov") ? el.id : (el.dataset.overlay || el.closest(".ov")?.id);
    if (el.classList.contains("ov") && ev.target !== el) return;
    if (id) closeModal(id);
  },
  "ui:confirm-ok": () => { finishConfirm(true); closeModal("confirmOv"); },
  "ui:confirm-cancel": () => { finishConfirm(false); closeModal("confirmOv"); },
};

/** 一个 click/input/change/keydown/error 委托器；table 是 { 'ns:verb': handler(el, ev) }。 */
export function mountActions(table, root = document) {
  root.addEventListener("click", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest("[data-action]") : null;
    if (!el) return;
    const fn = table[el.dataset.action];
    if (!fn) { console.warn("unknown action", el.dataset.action); return; }
    fn(el, ev);
  });
  root.addEventListener("input", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest("[data-input-action]") : null;
    if (!el) return;
    const fn = table[el.dataset.inputAction];
    if (!fn) { console.warn("unknown input action", el.dataset.inputAction); return; }
    fn(el, ev);
  });
  root.addEventListener("change", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest("[data-change-action]") : null;
    if (!el) return;
    const fn = table[el.dataset.changeAction];
    if (!fn) { console.warn("unknown change action", el.dataset.changeAction); return; }
    fn(el, ev);
  });
  root.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && modalStack.length) {
      const top = modalStack[modalStack.length - 1];
      closeModal(top.id);
      ev.preventDefault();
      return;
    }
    const el = ev.target && ev.target.closest ? ev.target.closest("[data-key-action]") : null;
    if (!el) return;
    const fn = table[el.dataset.keyAction];
    if (!fn) { console.warn("unknown key action", el.dataset.keyAction); return; }
    fn(el, ev);
  });
  root.addEventListener("error", (ev) => {
    const img = ev.target;
    if (!img || !img.matches || !img.matches("img[data-fallback]")) return;
    img.style.display = "none";
    const fb = img.parentNode && img.parentNode.querySelector(".fb");
    if (fb) fb.style.display = "block";
  }, true);
  root.addEventListener("click", (ev) => {
    if (!ev.target || !ev.target.closest || !ev.target.closest(".toast .rid")) return;
    const rid = ev.target.closest(".toast");
    if (rid && rid.dataset.requestId) {
      try { navigator.clipboard.writeText(rid.dataset.requestId); } catch (e) {}
    }
  });
}
