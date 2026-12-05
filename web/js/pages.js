// 发布页、回收站、发布令牌（admin）。
import { api } from "./api.js";
import { esc, confirmDialog, closeModal, openModal, toast } from "./dom.js";
import { getMe } from "./deck.js";

export function openPub() {
  openModal("pubov");
  document.getElementById("pubTitle").value = "";
  document.getElementById("pubSlug").value = "";
  document.getElementById("pubHtml").value = "";
  document.getElementById("pubPublic").checked = false;
  document.getElementById("pubMsg").textContent = "";
}
export function closePub() { closeModal("pubov"); }

export async function savePub() {
  const msg = document.getElementById("pubMsg");
  const body = {
    title: document.getElementById("pubTitle").value.trim(),
    slug: document.getElementById("pubSlug").value.trim(),
    html: document.getElementById("pubHtml").value,
    public: document.getElementById("pubPublic").checked,
  };
  if (!body.html.trim()) { msg.textContent = "先贴一段 HTML"; return; }
  msg.textContent = "发布中…";
  let d;
  try {
    d = await api("/api/pages", { method: "POST", body, silent: true });
  } catch (e) {
    msg.textContent = "没发上：" + (e.hint || e.code || "未知");
    return;
  }
  closePub();
  await paintPubBlock();
  if (d.url) window.open(d.url, "_blank");
}

async function loadToks() {
  try { return (await api("/api/publish-tokens", { silent: true })).tokens || []; } catch (e) { return []; }
}

function fmtAgo(ts) {
  if (!ts) return "从未用过";
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (m < 1) return "刚刚用过";
  if (m < 60) return m + " 分钟前用过";
  const h = Math.round(m / 60);
  if (h < 48) return h + " 小时前用过";
  return Math.round(h / 24) + " 天前用过";
}

async function renderToks() {
  const rows = await loadToks();
  const box = document.getElementById("pubTokList");
  if (!box) return;
  box.innerHTML = rows.map((t) => `
    <div style="display:flex;gap:8px;align-items:center;padding:7px 9px;border:1px solid var(--line);border-radius:9px;background:var(--panel)">
      <div style="min-width:0;flex:1">
        <div style="color:var(--tx)">${esc(t.label)}</div>
        <div style="color:var(--tx3);font-size:10.5px">创建于 ${new Date(t.created * 1000).toLocaleDateString()} · ${fmtAgo(t.last_used)}</div>
      </div>
      <button style="padding:4px 9px;font-size:11px;background:transparent;border:1px solid var(--line2);border-radius:8px;color:var(--bad);cursor:pointer" data-action="pages:revoke-token" data-id="${esc(t.id)}">吊销</button>
    </div>`).join("") || '<div style="color:var(--tx3)">还没有令牌。</div>';
}

export function openTok() {
  openModal("tokov");
  document.getElementById("tokMsg").textContent = "";
  renderToks();
}
export function closeTok() { closeModal("tokov"); }

export async function newTok() {
  const msg = document.getElementById("tokMsg");
  const label = document.getElementById("pubTokLabel").value.trim();
  let d;
  try {
    d = await api("/api/publish-tokens", { method: "POST", body: { label }, silent: true });
  } catch (e) {
    msg.textContent = "生成失败：" + (e.hint || e.code || "未知");
    return;
  }
  document.getElementById("pubTokLabel").value = "";
  msg.innerHTML = '只显示这一次，复制走：<br><code style="user-select:all;background:var(--bg2);padding:3px 5px;border-radius:6px;font-size:11px">' + esc(d.token) + "</code>";
  renderToks();
}

export async function delTok(id) {
  if (!(await confirmDialog({ title: "吊销令牌", message: "吊销这枚令牌？用它上传的接口会立刻 401。", danger: true }))) return;
  try { await api("/api/publish-tokens/" + id, { method: "DELETE" }); } catch (e) {}
  renderToks();
}

export async function paintPubBlock() {
  const wrap = document.getElementById("pubblock");
  const box = document.getElementById("pubbody");
  const note = document.getElementById("pub-note");
  if (!wrap || !box) return;
  const me = getMe();
  if (!me || me.role !== "admin") { wrap.hidden = true; return; }
  let list = [], trash = [];
  try {
    list = (await api("/api/pages", { silent: true })).pages || [];
    try { trash = (await api("/api/pages-trash", { silent: true })).items || []; } catch (e) {}
  } catch (e) { wrap.hidden = true; return; }
  if (!list.length && !trash.length) { wrap.hidden = true; return; }
  wrap.hidden = false;
  if (note) note.textContent = list.length + " 个 · 点开新标签";
  let h = list.map((pg) => {
    const slug = pg.slug || "";
    const title = pg.title || slug;
    const mono = (title || "?").slice(0, 1);
    const isHealth = slug.indexOf("health") === 0;
    const col = isHealth ? "#2f7d5d" : "#64748b";
    return `<div style="position:relative">`
      + `<a href="/pub/${esc(slug)}/" target="_blank" rel="noopener"`
      + ` style="display:flex;align-items:center;gap:8px;padding:6px 26px 6px 9px;border:1px solid var(--line);`
      + `border-radius:7px;background:var(--panel);text-decoration:none;overflow:hidden;min-height:46px">`
      + `<span style="flex:none;width:26px;height:26px;border-radius:6px;background:${esc(col)};`
      + `color:#fff;display:grid;place-items:center;font-size:12px;font-weight:600">${esc(mono)}</span>`
      + `<span style="flex:1;min-width:0">`
      + `<span style="display:block;font-size:12px;color:var(--tx);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(title)}</span>`
      + `<span style="display:block;font-size:10.5px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">/pub/${esc(slug)}/</span>`
      + `</span></a>`
      + `<button data-action="pages:delete" data-slug="${esc(slug)}" data-title="${esc(title)}" title="删除这一页"`
      + ` style="position:absolute;top:50%;right:2px;transform:translateY(-50%);width:24px;height:24px;`
      + `border:none;background:transparent;color:var(--tx3);font-size:16px;line-height:1;cursor:pointer;`
      + `border-radius:6px;display:grid;place-items:center;padding:0">×</button></div>`;
  }).join("");
  if (trash.length) {
    h += `<button data-action="pages:trash" style="display:flex;align-items:center;gap:8px;padding:6px 9px;`
      + `border:1px dashed var(--line2);border-radius:7px;background:transparent;color:var(--tx3);`
      + `font:inherit;font-size:12px;cursor:pointer;min-height:40px;text-align:left">`
      + `<span style="flex:1">回收站（${trash.length}）</span><span style="font-size:15px">↩</span></button>`;
  }
  box.innerHTML = h;
}

export async function delPage(slug, title) {
  if (!(await confirmDialog({ title: "删除页面", message: "删除「" + title + "」？\n\n/pub/" + slug + "/\n\n删除后不可恢复（会进回收站，可找回）。", danger: true }))) return;
  try {
    const d = await api("/api/pages/" + encodeURIComponent(slug), { method: "DELETE", silent: true });
    if (d.ok) { toast("已删除「" + title + "」，可在回收站恢复"); paintPubBlock(); }
    else toast("删除失败：" + (d.error || "未知"), { tone: "bad" });
  } catch (e) {
    toast("删除出错：" + (e.message || e), { tone: "bad" });
  }
}

export async function showTrash() {
  const box = document.getElementById("trashList");
  if (!box) return;
  openModal("trashOv");
  box.innerHTML = '<div style="color:var(--tx3);font-size:12px">读取中…</div>';
  let items = [];
  try { items = (await api("/api/pages-trash", { silent: true })).items || []; } catch (e) {
    box.innerHTML = '<div style="color:var(--tx3);font-size:12px">读取回收站失败</div>';
    return;
  }
  if (!items.length) {
    box.innerHTML = '<div style="color:var(--tx3);font-size:12px">回收站是空的</div>';
    return;
  }
  box.innerHTML = items.map((x) => `
    <div style="display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid var(--line);border-radius:8px">
      <span style="flex:1;min-width:0;font-size:12px">${esc(x.title || x.trashed)}<br><span style="color:var(--tx3);font-size:10.5px">${esc(x.trashed || "")}</span></span>
      <button class="btn" data-action="pages:restore" data-trashed="${esc(x.trashed || "")}" style="padding:4px 9px;font-size:11px">恢复</button>
    </div>`).join("");
}

export async function restorePage(trashed) {
  try {
    const d = await api("/api/pages-trash/" + encodeURIComponent(trashed) + "/restore", { method: "POST", silent: true });
    if (d.ok) { toast("已恢复 /pub/" + d.slug + "/"); closeModal("trashOv"); paintPubBlock(); }
    else toast("恢复失败：" + (d.error || "未知"), { tone: "bad" });
  } catch (e) {
    toast("恢复出错：" + (e.message || e), { tone: "bad" });
  }
}

export const actions = {
  "pages:new": () => openPub(),
  "pages:tokens": () => openTok(),
  "pages:save": () => savePub(),
  "pages:new-token": () => newTok(),
  "pages:revoke-token": (el) => delTok(el.dataset.id),
  "pages:delete": (el) => delPage(el.dataset.slug, el.dataset.title),
  "pages:trash": () => showTrash(),
  "pages:restore": (el) => restorePage(el.dataset.trashed),
};
