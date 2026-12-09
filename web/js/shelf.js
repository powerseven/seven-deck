// 我的书架（decisions/0099）：只走本站 API，点书经 handoff 进 /reader/。
import { api, errText } from "./api.js";
import { closeModal, confirmDialog, esc, openModal, toast } from "./dom.js";

let ITEMS = [];
let EDIT_ID = "";
const PICK = { q: "", items: [], total: 0, hasMore: false, hint: "", seq: 0, timer: null, loading: false };
const STATUS = { wishlist: "想读", in_progress: "在读", finished: "读完" };

export function mount() {
  return !!document.getElementById("shelfbody");
}

function paintEmpty(box) {
  box.innerHTML = '<div class="shelf-empty">书架还是空的，去家庭书库选一本。'
    + ' <button class="btn ok" data-action="shelf:pick">+ 添加书籍</button></div>';
}

function coverHtml(it) {
  const first = esc((it.title || "?").slice(0, 1) || "?");
  if (!it.cover_url) return '<span class="fb">' + first + "</span>";
  return '<img src="' + esc(it.cover_url) + '" loading="lazy" alt="" data-fallback="1">'
    + '<span class="fb" style="display:none">' + first + "</span>";
}

function progressHtml(it) {
  const pct = typeof it.progress_percent === "number" ? it.progress_percent : null;
  const bits = [];
  if (pct !== null) bits.push('<span class="shelf-pct">' + pct + "%</span>");
  if (it.progress_text) bits.push('<span class="shelf-pt">' + esc(it.progress_text) + "</span>");
  return bits.join(" ");
}

function paint() {
  const box = document.getElementById("shelfbody");
  const note = document.getElementById("shelf-note");
  if (!box) return;
  if (!ITEMS.length) {
    if (note) note.textContent = "还没有书";
    paintEmpty(box);
    return;
  }
  if (note) note.textContent = ITEMS.length + " 本 · 点书去读";
  box.innerHTML = '<div class="shelf-grid">' + ITEMS.map((it) => {
    const st = STATUS[it.status] || "想读";
    const off = it.availability !== "active";
    return '<div class="shelf-card' + (off ? " off" : "") + '">'
      + '<a class="shelf-open" href="/reader/" data-action="shelf:read" data-id="' + esc(it.catalog_id) + '" title="' + esc(it.title) + '">'
      + '<span class="shelf-cover">' + coverHtml(it) + "</span>"
      + '<span class="shelf-title">' + esc(it.title) + "</span>"
      + '<span class="shelf-sub">' + esc(it.author || "") + (it.year ? " · " + esc(it.year) : "") + "</span>"
      + '<span class="shelf-line"><span class="shelf-st">' + esc(st) + "</span>" + progressHtml(it) + "</span>"
      + (it.note ? '<span class="shelf-note">' + esc(it.note) + "</span>" : "")
      + (off ? '<span class="shelf-off">已下架/暂不可读</span>' : "")
      + "</a>"
      + '<button class="btn shelf-edit" data-action="shelf:edit" data-id="' + esc(it.catalog_id) + '">记录</button>'
      + "</div>";
  }).join("") + "</div>";
}

export async function load() {
  const box = document.getElementById("shelfbody");
  if (!box) return;
  box.innerHTML = '<div class="shelf-loading">加载中…</div>';
  try {
    const d = await api("/api/bookshelf", { silent: true });
    ITEMS = Array.isArray(d.items) ? d.items : [];
    paint();
  } catch (e) {
    const note = document.getElementById("shelf-note");
    if (note) note.textContent = "取不到";
    box.innerHTML = '<div class="shelf-empty">书架暂时取不到 · '
      + '<button class="btn" data-action="shelf:retry">重试</button></div>';
  }
}

function renderPick() {
  const body = document.getElementById("shelfPickBody");
  const msg = document.getElementById("shelfPickMsg");
  const more = document.getElementById("shelfPickMore");
  if (!body) return;
  if (msg) msg.textContent = PICK.hint || (PICK.loading ? "读取中…" : "共 " + PICK.total + " 本可加入");
  if (!PICK.items.length) {
    body.innerHTML = '<div class="shelf-empty">' + esc(PICK.hint || "没有可选的书") + "</div>";
  } else {
    body.innerHTML = PICK.items.map((it) => {
      const first = esc((it.title || "?").slice(0, 1) || "?");
      const cover = it.cover_url
        ? '<img src="' + esc(it.cover_url) + '" loading="lazy" alt="" data-fallback="1"><span class="fb" style="display:none">' + first + "</span>"
        : '<span class="fb">' + first + "</span>";
      return '<div class="pi shelf-pi">'
        + '<span class="shelf-pi-cover">' + cover + "</span>"
        + '<span class="shelf-pi-t"><b>' + esc(it.title) + "</b><span>"
        + esc(it.author || "") + (it.year ? " · " + esc(it.year) : "") + "</span></span>"
        + (it.in_shelf
          ? '<span class="shelf-in">已在书架</span>'
          : '<button class="btn ok" data-action="shelf:add" data-id="' + esc(it.catalog_id) + '">加入</button>')
        + "</div>";
    }).join("");
  }
  if (more) {
    more.innerHTML = PICK.hasMore
      ? '<button class="btn" data-action="shelf:more">加载更多</button>'
      : "";
  }
}

async function loadCandidates(reset) {
  const seq = ++PICK.seq;
  const offset = reset ? 0 : PICK.items.length;
  PICK.loading = true;
  if (reset) PICK.items = [];
  renderPick();
  try {
    const qs = "?q=" + encodeURIComponent(PICK.q) + "&offset=" + offset + "&limit=12";
    const d = await api("/api/bookshelf/candidates" + qs, { silent: true });
    if (seq !== PICK.seq) return;
    PICK.items = reset ? (d.items || []) : PICK.items.concat(d.items || []);
    PICK.total = Number(d.total || 0);
    PICK.hasMore = !!d.has_more;
    PICK.hint = d.hint || "";
  } catch (e) {
    if (seq !== PICK.seq) return;
    PICK.hint = errText(e, "书库暂时取不到");
  } finally {
    if (seq === PICK.seq) {
      PICK.loading = false;
      renderPick();
    }
  }
}

function openPick() {
  const q = document.getElementById("shelfPickQ");
  if (q) q.value = "";
  PICK.q = "";
  PICK.items = [];
  PICK.total = 0;
  PICK.hasMore = false;
  PICK.hint = "";
  openModal("shelfPickOv");
  loadCandidates(true);
}

function searchInput(el) {
  const value = String(el.value || "").trim();
  if (PICK.timer) clearTimeout(PICK.timer);
  if (value.length > 100) {
    PICK.hint = "搜索词不能超过 100 字";
    renderPick();
    return;
  }
  PICK.q = value;
  PICK.timer = setTimeout(() => loadCandidates(true), 250);
}

async function addBook(id) {
  try {
    await api("/api/bookshelf", { method: "POST", body: { catalog_id: id }, silent: true });
    toast("已加入书架");
    await load();
    await loadCandidates(true);
  } catch (e) {
    toast(errText(e, "加入失败"), { tone: "bad" });
  }
}

function openEdit(id) {
  const it = ITEMS.find((x) => x.catalog_id === id);
  if (!it) return;
  EDIT_ID = id;
  const title = document.getElementById("shelfEditTitle");
  if (title) title.textContent = it.title || "阅读记录";
  const st = document.getElementById("shelfEditStatus");
  if (st) st.value = STATUS[it.status] ? it.status : "wishlist";
  const pct = document.getElementById("shelfEditPercent");
  if (pct) pct.value = typeof it.progress_percent === "number" ? String(it.progress_percent) : "";
  const text = document.getElementById("shelfEditText");
  if (text) text.value = it.progress_text || "";
  const note = document.getElementById("shelfEditNote");
  if (note) note.value = it.note || "";
  const msg = document.getElementById("shelfEditMsg");
  if (msg) msg.textContent = "";
  openModal("shelfEditOv");
}

async function saveEdit() {
  const msg = document.getElementById("shelfEditMsg");
  const st = document.getElementById("shelfEditStatus");
  const pct = document.getElementById("shelfEditPercent");
  const text = document.getElementById("shelfEditText");
  const note = document.getElementById("shelfEditNote");
  const raw = String((pct && pct.value) || "").trim();
  if (raw && !/^\d{1,3}$/.test(raw)) {
    if (msg) msg.textContent = "进度要填 0–100 的整数，或者留空";
    return;
  }
  if (raw && Number(raw) > 100) {
    if (msg) msg.textContent = "进度不能超过 100";
    return;
  }
  const body = {
    status: (st && st.value) || "wishlist",
    progress_percent: raw === "" ? null : Number(raw),
    progress_text: String((text && text.value) || ""),
    note: String((note && note.value) || ""),
  };
  try {
    await api("/api/bookshelf/" + encodeURIComponent(EDIT_ID), { method: "PATCH", body, silent: true });
  } catch (e) {
    if (msg) msg.textContent = "没存上：" + errText(e, "未知错误");
    return;
  }
  closeModal("shelfEditOv");
  await load();
}

async function removeBook() {
  const it = ITEMS.find((x) => x.catalog_id === EDIT_ID);
  if (!it) return;
  const ok = await confirmDialog({
    title: "移出书架", message: "把「" + it.title + "」移出你的书架？阅读记录和备注会一起删掉。", danger: true,
  });
  if (!ok) return;
  try {
    await api("/api/bookshelf/" + encodeURIComponent(EDIT_ID), { method: "DELETE", silent: true });
  } catch (e) {
    const msg = document.getElementById("shelfEditMsg");
    if (msg) msg.textContent = "没移出：" + errText(e, "未知错误");
    return;
  }
  closeModal("shelfEditOv");
  await load();
}

async function readBook(el, ev) {
  if (ev && ev.preventDefault) ev.preventDefault();
  const it = ITEMS.find((x) => x.catalog_id === el.dataset.id);
  if (!it) return;
  if (it.availability !== "active") {
    toast(it.reader_hint || "这本书已下架/暂不可读", { tone: "warn" });
    return;
  }
  if (!it.reader_ready) {
    toast(it.reader_hint || "阅读器暂时不可用", { tone: "warn" });
    return;
  }
  try {
    const d = await api("/api/handoff/reader", {
      method: "POST", body: { then: it.reader_then || "/reader/" }, silent: true,
    });
    if (d && d.url) {
      if (window.open) window.open(d.url, "_blank", "noopener");
      else window.location.assign(d.url);
    }
  } catch (e) {
    toast(errText(e, "阅读器暂时不可用"), { tone: "bad" });
  }
}

export const actions = {
  "shelf:pick": () => openPick(),
  "shelf:search": (el) => searchInput(el),
  "shelf:more": () => loadCandidates(false),
  "shelf:add": (el) => addBook(el.dataset.id),
  "shelf:edit": (el) => openEdit(el.dataset.id),
  "shelf:read": (el, ev) => readBook(el, ev),
  "shelf:save": () => saveEdit(),
  "shelf:remove": () => removeBook(),
  "shelf:retry": () => load(),
  "shelf:close": () => closeModal("shelfPickOv"),
  "shelf:close-edit": () => closeModal("shelfEditOv"),
};
