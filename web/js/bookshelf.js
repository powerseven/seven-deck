// 个人书架：首页独立模块 + 选书/记录弹层。数据只来自 deck 自己的接口，
// 阅读跳转复用现有 handoff（不在 deck 里重造阅读器）。
import { api, errText } from "./api.js";
import { $, esc, toast, openModal, closeModal, confirmDialog } from "./dom.js";

const PREVIEW = 12;
const PAGE = 20;
let ITEMS = [];
let TOTAL = 0;
let CAND_OFFSET = 0;
let ALL_OFFSET = 0;
let EDIT_ID = "";
let EDIT_TITLE = "";
let SEARCH_TIMER = null;

function usd(n) {
  return Math.max(0, Math.min(100, Math.round(Number(n) || 0)));
}

function cover(it) {
  if (it.cover_url) {
    return `<img src="${esc(it.cover_url)}" loading="lazy" data-fallback="1" alt="">`
      + `<span class="fb" style="display:none">${esc((it.title || "?").slice(0, 1))}</span>`;
  }
  return `<span class="fb">${esc((it.title || "?").slice(0, 1))}</span>`;
}

function emptyState(text) {
  return `<div class="shelf-empty"><p>${esc(text)}</p>`
    + `<button class="btn ok" data-action="shelf:add" style="padding:4px 12px;font-size:12px">去家庭书库挑一本</button></div>`;
}

function progressLine(it) {
  const rec = it.record;
  if (!rec) return "还没记录进度";
  const p = usd(rec.progress);
  return `<span class="shelf-prog"><i style="width:${p}%"></i></span>`
    + `<span class="shelf-pct">${p}%</span>`;
}

function card(it) {
  const gone = it.available === false;
  const noLink = !it.read_url || gone;
  const rec = it.record;
  const note = rec && rec.note
    ? `<div class="shelf-note" title="${esc(rec.note)}">${esc(rec.note)}</div>` : "";
  const flag = gone ? '<span class="shelf-gone">书库中已找不到</span>' : "";
  const href = noLink ? "#" : esc(it.read_url);
  const linkData = `data-book="${esc(it.book_id)}" data-then="${esc(it.read_then)}"`
    + ` data-read-url="${esc(it.read_url)}" data-gone="${gone ? "1" : "0"}"`;
  return `<div class="nc shelf-card">
    <a class="nc-a" href="${href}" data-action="shelf:open" ${linkData} title="${esc(it.title)}">${cover(it)}</a>
    <div class="nc-b">
      <a class="t shelf-t" href="${href}" data-action="shelf:open" ${linkData} title="${esc(it.title)}">${esc(it.title)}</a>
      <div class="s">${esc(it.author || "未知作者")} ${flag}</div>
      <div class="shelf-meta">${progressLine(it)}</div>
      ${note}
      <div class="shelf-acts">
        <button class="btn no" data-action="shelf:record" data-book="${esc(it.book_id)}"
          data-title="${esc(it.title)}" data-progress="${rec ? usd(rec.progress) : 0}"
          data-note="${esc(rec ? rec.note : "")}" style="padding:2px 8px;font-size:11px">记录</button>
        <button class="btn no" data-action="shelf:remove" data-book="${esc(it.book_id)}"
          data-title="${esc(it.title)}" style="padding:2px 8px;font-size:11px">移出</button>
      </div>
    </div>
  </div>`;
}

export function paint(items, total) {
  if (Array.isArray(items)) ITEMS = items;
  if (typeof total === "number") TOTAL = total;
  const box = $("shelfbody");
  if (!box) return;
  const note = $("shelf-note");
  if (note) note.textContent = TOTAL ? `你自己选的书 · ${TOTAL} 本 · 只在本站可见` : "你自己选的书 · 只在本站可见";
  box.innerHTML = ITEMS.length
    ? ITEMS.slice(0, PREVIEW).map(card).join("")
    : emptyState("书架还是空的");
}

export async function load() {
  try {
    const d = await api(`/api/bookshelf?limit=${PREVIEW}`, { silent: true });
    paint(d.items || [], d.total || 0);
    return d;
  } catch (e) {
    const box = $("shelfbody");
    if (box) box.innerHTML = emptyState("暂时读不到个人书架");
    return null;
  }
}

// ── 选书 ────────────────────────────────────────────────────────────

function candidateRow(it) {
  const action = it.on_shelf
    ? '<span style="font-size:11px;color:var(--tx3)">已在书架</span>'
    : `<button class="btn ok" data-action="shelf:pick" data-book="${esc(it.book_id)}" style="padding:3px 10px;font-size:11.5px">加入</button>`;
  return `<div class="shelf-cand">
    <span class="shelf-cand-a">${cover(it)}</span>
    <span class="shelf-cand-b"><b>${esc(it.title)}</b><em>${esc(it.author || "未知作者")}</em></span>
    ${action}
  </div>`;
}

async function paintCandidates(q) {
  const box = $("shelfResults");
  const msg = $("shelfMsg");
  if (!box) return;
  if (msg) msg.textContent = "正在查家庭书库…";
  try {
    const d = await api(`/api/bookshelf/candidates?q=${encodeURIComponent(q || "")}&limit=20`, { silent: true });
    CAND_OFFSET = (d.offset || 0) + (d.items || []).length;
    box.innerHTML = (d.items || []).length
      ? d.items.map(candidateRow).join("")
      : '<div class="shelf-empty"><p>书库里没有匹配的书</p></div>';
    if (msg) msg.textContent = d.total ? `共 ${d.total} 本，可继续输入关键词` : "";
  } catch (e) {
    box.innerHTML = "";
    if (msg) msg.textContent = errText(e, "家庭书库暂时读不到");
  }
}

export function openPicker() {
  openModal("shelfOv");
  const q = $("shelfQ");
  if (q) q.value = "";
  paintCandidates("");
}

// ── 全部书架 ────────────────────────────────────────────────────────

async function paintAll(reset) {
  const box = $("shelfAllBody");
  if (!box) return;
  if (reset) {
    ALL_OFFSET = 0;
    box.innerHTML = '<div class="shelf-empty"><p>加载中…</p></div>';
  }
  try {
    const d = await api(`/api/bookshelf?offset=${ALL_OFFSET}&limit=${PAGE}`, { silent: true });
    const html = (d.items || []).map(card).join("");
    if (reset) box.innerHTML = html || emptyState("书架还是空的");
    else box.insertAdjacentHTML("beforeend", html);
    ALL_OFFSET += (d.items || []).length;
    const more = $("shelfAllMore");
    if (more) more.hidden = !d.has_more;
    if (reset) paint(d.items || [], d.total || 0);
  } catch (e) {
    if (reset) box.innerHTML = '<div class="shelf-empty"><p>暂时读不到书架</p></div>';
    const more = $("shelfAllMore");
    if (more) more.hidden = true;
  }
}

export function openAll() {
  openModal("shelfAllOv");
  paintAll(true);
}

// ── 增删与记录 ──────────────────────────────────────────────────────

async function addBook(bookId) {
  try {
    await api("/api/bookshelf", { method: "POST", body: { book_id: String(bookId) } });
    toast("已加入个人书架");
    await Promise.all([load(), paintCandidates($("shelfQ") ? $("shelfQ").value : "")]);
    if ($("shelfAllOv") && $("shelfAllOv").classList.contains("on")) paintAll(true);
  } catch (e) {
    toast(errText(e, "加入失败"), { tone: "bad" });
  }
}

async function removeBook(bookId, title) {
  const yes = await confirmDialog({
    title: "移出个人书架",
    message: `把《${title || bookId}》从你的书架移出？\n阅读记录会保留，之后还能再加回来。`,
    okText: "移出",
    danger: true,
  });
  if (!yes) return;
  try {
    await api(`/api/bookshelf/${encodeURIComponent(bookId)}`, { method: "DELETE" });
    toast("已移出书架");
    await load();
    if ($("shelfAllOv") && $("shelfAllOv").classList.contains("on")) paintAll(true);
  } catch (e) {
    toast(errText(e, "移出失败"), { tone: "bad" });
  }
}

export function openRecord(el) {
  EDIT_ID = el.dataset.book || "";
  EDIT_TITLE = el.dataset.title || "";
  const who = $("recBook");
  if (who) who.textContent = EDIT_TITLE || `书 #${EDIT_ID}`;
  const prog = $("recProgress");
  if (prog) prog.value = String(usd(el.dataset.progress || 0));
  const note = $("recNote");
  if (note) note.value = el.dataset.note || "";
  const msg = $("recMsg");
  if (msg) msg.textContent = "";
  openModal("recOv");
}

async function saveRecord() {
  const progEl = $("recProgress");
  const noteEl = $("recNote");
  const msg = $("recMsg");
  const value = progEl && progEl.value.trim() !== "" ? Number(progEl.value) : NaN;
  if (!Number.isInteger(value) || value < 0 || value > 100) {
    if (msg) msg.textContent = "进度要填 0–100 的整数";
    return;
  }
  try {
    await api(`/api/reading-records/${encodeURIComponent(EDIT_ID)}`, {
      method: "PUT",
      body: { progress: value, note: noteEl ? noteEl.value : "" },
    });
    closeModal("recOv");
    toast("阅读记录已保存");
    await load();
    if ($("shelfAllOv") && $("shelfAllOv").classList.contains("on")) paintAll(true);
  } catch (e) {
    if (msg) msg.textContent = errText(e, "保存失败");
  }
}

async function deleteRecord() {
  const yes = await confirmDialog({
    title: "删除阅读记录",
    message: "删掉这本书的进度和备注？书架条目会保留。",
    okText: "删除",
    danger: true,
  });
  if (!yes) return;
  try {
    await api(`/api/reading-records/${encodeURIComponent(EDIT_ID)}`, { method: "DELETE" });
    closeModal("recOv");
    toast("阅读记录已删除");
    await load();
    if ($("shelfAllOv") && $("shelfAllOv").classList.contains("on")) paintAll(true);
  } catch (e) {
    const msg = $("recMsg");
    if (msg) msg.textContent = errText(e, "删除失败");
  }
}

// ── 阅读跳转（handoff）─────────────────────────────────────────────

export async function openBook(el, ev) {
  if (ev) {
    ev.preventDefault();
    ev.stopPropagation();
  }
  const item = ITEMS.find((x) => String(x.book_id) === String(el.dataset.book)) || {};
  const gone = item.available === false || el.dataset.gone === "1";
  const readUrl = item.read_url || el.dataset.readUrl || "";
  if (gone) {
    toast("这本书已从家庭书库删除，只能移出书架", { tone: "warn" });
    return;
  }
  if (!readUrl) {
    toast("管理员还没配置看书公网地址", { tone: "warn" });
    return;
  }
  // 先同步开窗，避免异步请求后被浏览器拦截。新窗口必须是独立的安全上下文，
  // 不能通过 window.opener 反向导航 deck（reverse tabnabbing）。
  const win = window.open("about:blank", "_blank");
  if (win) {
    try { win.opener = null; } catch (e) { /* 极旧浏览器：静默降级，不阻断跳转 */ }
  }
  try {
    const d = await api("/api/handoff/reader", {
      method: "POST",
      body: { then: item.read_then || el.dataset.then || `/reader/read/${el.dataset.book}` },
    });
    if (win && d && d.url) win.location.replace(d.url);
    else if (win) win.close();
  } catch (e) {
    if (win) win.close();
    const code = e && e.code;
    const text = code === "not_bound" ? "先到账号中心绑定/重绑看书账号"
      : code === "not_configured" ? "管理员还没配置看书公网地址"
      : "阅读器暂时连不上，书架还在";
    toast(text, { tone: "bad" });
  }
}

export const actions = {
  "shelf:add": () => openPicker(),
  "shelf:all": () => openAll(),
  "shelf:open": (el, ev) => openBook(el, ev),
  "shelf:pick": (el) => addBook(el.dataset.book),
  "shelf:remove": (el) => removeBook(el.dataset.book, el.dataset.title),
  "shelf:record": (el, ev) => { if (ev) ev.preventDefault(); openRecord(el); },
  "shelf:save-record": () => saveRecord(),
  "shelf:delete-record": () => deleteRecord(),
  "shelf:more": () => paintAll(false),
  "shelf:search": (el) => {
    if (SEARCH_TIMER) clearTimeout(SEARCH_TIMER);
    SEARCH_TIMER = setTimeout(() => paintCandidates(el.value || ""), 250);
  },
};
