// 外网收藏 CRUD 与摘要（decisions/0015）。
import { api } from "./api.js";
import { esc, confirmDialog, closeModal, openModal } from "./dom.js";
import { getVisibility } from "./deck.js";

let BM_LIST = [];

async function loadBookmarks() {
  try { return (await api("/api/bookmarks", { silent: true })).bookmarks || []; } catch (e) { return []; }
}

async function ensureSummary(b) {
  const el = document.getElementById("sum-" + b.id);
  if (!el) return;
  try {
    const d = await api("/api/summary", { method: "POST", body: { url: b.url, name: b.name }, silent: true });
    if (d.summary) {
      el.textContent = d.summary.summary || b.desc || "（这站没给出摘要）";
      el.title = d.summary.title || "";
    } else {
      el.textContent = b.desc || "（拿不到摘要）";
    }
  } catch (e) {
    el.textContent = b.desc || "（拿不到摘要）";
  }
}

export function openBm(id) {
  const b = id ? BM_LIST.find((x) => x.id === id) : null;
  openModal("bmov");
  document.getElementById("bmId").value = b ? b.id : "";
  document.getElementById("bmName").value = b ? b.name : "";
  document.getElementById("bmUrl").value = b ? b.url : "";
  document.getElementById("bmDesc").value = b ? (b.desc || "") : "";
  document.getElementById("bmTitle").textContent = b ? "编辑收藏" : "添加收藏";
  document.getElementById("bmMsg").textContent = "";
}

export function closeBm() { closeModal("bmov"); }

export async function saveBm() {
  const id = document.getElementById("bmId").value;
  const body = {
    name: document.getElementById("bmName").value.trim(),
    url: document.getElementById("bmUrl").value.trim(),
    desc: document.getElementById("bmDesc").value.trim(),
  };
  const msg = document.getElementById("bmMsg");
  if (!body.name || !body.url) { msg.textContent = "名字和网址都要填"; return; }
  try {
    await api(id ? "/api/bookmarks/" + id : "/api/bookmarks", {
      method: id ? "PATCH" : "POST", body, silent: true,
    });
  } catch (e) {
    msg.textContent = "没存上：" + (e.hint || e.code || "未知");
    return;
  }
  closeBm();
  await paintExtBlock();
}

export async function delBm(id) {
  const b = BM_LIST.find((x) => x.id === id);
  if (!b) return;
  if (!(await confirmDialog({ title: "删除收藏", message: "删掉这条收藏「" + b.name + "」？", danger: true }))) return;
  try { await api("/api/bookmarks/" + id, { method: "DELETE" }); } catch (e) {}
  await paintExtBlock();
}

export async function paintExtBlock() {
  const box = document.getElementById("extbody");
  const wrap = document.getElementById("extblock");
  const note = document.getElementById("ext-note");
  if (!box || !wrap) return;
  let list = [];
  try { list = await loadBookmarks(); } catch (e) { list = []; }
  const allow = getVisibility().ext !== undefined ? getVisibility().ext : null;
  const bare = (x) => String((x && x.id) || "").replace(/^builtin:/, "");
  const shown = (allow == null) ? list : list.filter((x) => allow.includes(bare(x)));
  if (!shown.length) {
    wrap.hidden = false;
    if (note) note.textContent = "还没有收藏";
    box.innerHTML = '<div style="color:var(--tx3);font-size:13px">还没有收藏，点右上角「+ 添加」加一个。</div>';
    BM_LIST = [];
    return;
  }
  wrap.hidden = false;
  if (note) note.textContent = shown.length + " 项 · 点开新标签";
  BM_LIST = shown;
  box.innerHTML = shown.map((b) => {
    const mono = (b.mono || (b.name || "?").slice(0, 2)).slice(0, 2);
    const col = b.color || "#64748b";
    const host = String(b.url || "").replace(/^https?:\/\//, "").split("/")[0];
    return `<div class="sc ext">
      <a class="ext-a" href="/go?url=${encodeURIComponent(b.url)}&name=${encodeURIComponent(b.name || "")}"
         target="_blank" rel="noopener" title="${esc(b.url)}"
         style="display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line);border-radius:7px;background:var(--panel);text-decoration:none;overflow:hidden;min-height:46px">
        <span style="flex:none;width:26px;height:26px;border-radius:6px;background:${esc(col)};color:#fff;display:grid;place-items:center;font-size:11px;font-weight:600">${esc(mono)}</span>
        <span class="ext-t" style="flex:1;min-width:0">
          <span style="display:block;font-size:12px;color:var(--tx);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(b.name || "")}</span>
          <span class="ds" style="display:block;font-size:10.5px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" id="sum-${esc(b.id)}">${esc(b.summary || host)}</span>
        </span>
      </a>
      ${b.builtin ? "" : `<button class="iconbtn bm-act bm-edit" title="编辑这条收藏" data-action="bookmarks:edit" data-id="${esc(b.id)}">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg>
      </button>
      <button class="iconbtn bm-act bm-del" title="删掉这条收藏" data-action="bookmarks:delete" data-id="${esc(b.id)}">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14h10l1-14"/></svg>
      </button>`}
    </div>`;
  }).join("");
  for (const b of shown) { if (!b.summary) ensureSummary(b); }
}

export const actions = {
  "bookmarks:new": () => openBm(),
  "bookmarks:edit": (el) => openBm(el.dataset.id),
  "bookmarks:delete": (el) => delBm(el.dataset.id),
  "bookmarks:save": () => saveBm(),
};
