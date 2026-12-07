// 服务卡、命令面板、健康点、应用免登录改道、团队动态。
import { api } from "./api.js";
import { esc, closeModal, openModal } from "./dom.js";
import { getData, getMe } from "./deck.js";
import { openMusic } from "./now.js";

let SSO_APPS = [];
let SSO_LOADING = null;
let PAL = [];
let healthArmed = false;

export function openPal() {
  PAL = (getData()?.services || []).map((s) => ({ n: s.name, s: s.group, m: s.mono, c: s.color, u: s.url }));
  openModal("ov");
  const q = document.getElementById("pq");
  if (q) { q.value = ""; renderPal(); q.focus(); }
}
export function closePal() { closeModal("ov"); }
export function renderPal() {
  const q = (document.getElementById("pq")?.value || "").toLowerCase();
  const r = PAL.filter((x) => !q || String(x.n).toLowerCase().includes(q) || String(x.s).toLowerCase().includes(q)).slice(0, 9);
  const box = document.getElementById("plist");
  if (!box) return;
  box.innerHTML = r.length ? r.map((x, i) => `
    <div class="pi ${i === 0 ? "sel" : ""}" data-action="palette:open" data-url="${esc(x.u)}">
      <span class="lg" style="background:${esc(x.c)};color:${inkOf(x.c)}">${esc(x.m)}</span>
      <span>${esc(x.n)}</span><span class="sub">${esc(x.s)}</span>
    </div>`).join("") : '<div class="pi" style="color:var(--tx3)">没有匹配</div>';
}
export function palGo(u) { closePal(); window.open(u, "_blank"); }

/* 服务色来自配置；字色按相对亮度挑，墨色写死字面量（decisions/0057）。 */
export function inkOf(c) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(c || "").trim());
  if (!m) return "#fff";
  const n = parseInt(m[1], 16);
  const lin = (i) => {
    const v = ((n >> (i * 8)) & 255) / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  const L = 0.2126 * lin(2) + 0.7152 * lin(1) + 0.0722 * lin(0);
  return L > 0.2 ? "#101419" : "#fff";
}

/* 按 URL 认出是哪个应用（看主机名，不看子串）；服务卡的 data-svc 是更可靠的提示。 */
export function appOf(url, hint = "") {
  if (hint && (SSO_APPS || []).some((a) => a.key === hint)) return hint;
  let u = null;
  try { u = new URL(url); } catch (e) { return null; }
  const host = u.hostname || "";
  const path = u.pathname + (u.search || "");
  if (path.indexOf("/ting/") === 0 || path.indexOf("/pod/") === 0) return null;
  for (const a of SSO_APPS) {
    if (a.host && host.indexOf(a.host) !== -1) return a.key;
  }
  if (path.indexOf("/audiobookshelf") !== -1) return "abs";
  if (path.indexOf("/web/") !== -1) return "emby";
  if (path.indexOf("/book/") !== -1) return "calibre";
  return null;
}

export function landingOf(svc, u) {
  const path = u.pathname + (u.search || '') + (u.hash || '');
  const spec = (SSO_APPS || []).find((a) => a.key === svc);
  const prefix = spec ? spec.prefix : "";
  if (prefix && prefix !== "/" && path.indexOf(prefix) === 0) return path;
  if (svc === "abs") return "/";
  if (svc === "emby") return "/web/index.html" + (u.search || "") + (u.hash || "");
  if (svc === "calibre") {
    if (path.indexOf("/reader") === 0) return path;
    return "/";
  }
  if (svc === "moviepilot") {
    const h = u.hash || "";
    return h ? ("/" + h) : "/#/dashboard";
  }
  return path;
}

/* 统一走票据：拿不到就照旧直接打开。 */
export async function openApp(url, target, hint = "") {
  const svc = appOf(url, hint);
  const V = (getMe() && getMe().vault) || {};
  if (!svc || !V[svc]) { window.open(url, target || "_blank"); return; }
  let u = null;
  try { u = new URL(url); } catch (e) { window.open(url, target || "_blank"); return; }
  if (svc === "abs" && u.hostname === location.hostname) {
    try { if (localStorage.getItem("token")) { window.open(url, target || "_blank"); return; } } catch (e) {}
  }
  const then = landingOf(svc, u);
  try {
    const d = await api("/api/handoff/" + svc, { method: "POST", body: { then }, silent: true });
    if (d && d.url) { window.open(d.url, target || "_blank"); return; }
  } catch (e) {}
  window.open(url, target || "_blank");
}

export function loadSSOApps() {
  if (SSO_APPS.length) return Promise.resolve(SSO_APPS);
  if (SSO_LOADING) return SSO_LOADING; // 连点只发一次；失败后下一次点击可重试
  SSO_LOADING = api("/api/sso-apps", { silent: true })
    .then((d) => { SSO_APPS = (d && d.apps) || []; return SSO_APPS; })
    .catch(() => { SSO_APPS = []; return SSO_APPS; })
    .finally(() => { SSO_LOADING = null; });
  return SSO_LOADING;
}

/* 顶部健康点：deck 里不带 up 时单独问；3 秒必须给结果。 */
export function armHealthFallback() {
  if (healthArmed) return;
  healthArmed = true;
  setTimeout(() => {
    const el = document.getElementById("health");
    if (!el) return;
    if (/连接中/.test(el.textContent || "")) {
      el.innerHTML = '<span class="dot" style="background:var(--tx3)"></span>—';
      el.title = "探测超时（3s），点一下可重试";
      el.style.cursor = "pointer";
      el.dataset.action = "health:retry";
    }
  }, 3000);
}

export async function paintHealth(services) {
  const el = document.getElementById("health");
  if (!el) return;
  let up = {};
  let rows = [];
  try {
    const d = await api("/api/health/services", { silent: true });
    up = (d && d.up) || {};
    rows = (d && d.services) || [];
  } catch (e) { up = {}; rows = []; }
  // 兼容旧服务端：没有 services 数组时退回 up 布尔表。
  if (!rows.length) {
    rows = Object.keys(up).map((id) => ({
      id, status: up[id] ? "up" : "down", checked_at: "", required: false,
    }));
  }
  if (!rows.length) {
    el.innerHTML = '<span class="dot" style="background:var(--tx3)"></span>未探测';
    el.title = "探测接口没有返回结果";
    return;
  }
  const labels = { up: "在线", down: "离线", timeout: "超时", unconfigured: "未配置", unknown: "未探测" };
  const alive = rows.filter((r) => r.status === "up").length;
  const tone = alive === rows.length ? "ok" : (alive ? "warn" : "bad");
  el.innerHTML = `<span class="dot" style="background:var(--${tone})"></span>${alive} / ${rows.length} 在线`;
  const bad = rows.filter((r) => r.status !== "up")
    .map((r) => `${r.name || r.id}（${labels[r.status] || r.status || "未知"}）`).join("、");
  // 最近探测时间：取所有 checked_at 里的最大值，没有就明说没探过。
  const stamps = rows.map((r) => r.checked_at).filter(Boolean).sort();
  const stamp = stamps.length ? String(stamps[stamps.length - 1]).replace("T", " ").slice(0, 16) : "";
  el.title = (bad ? ("未在线：" + bad) : `探过 ${rows.length} 个服务，全部在线`)
    + (stamp ? ` · 最近探测 ${stamp}` : " · 还没有探测时间");
  const statusOf = {};
  rows.forEach((r) => { statusOf[r.id] = r.status; });
  (services || []).forEach((s) => {
    const key = s.key || s.id;
    if (!key || !(key in statusOf)) return;
    const dot = document.querySelector(`[data-svc="${key}"] .dot`);
    if (dot) dot.style.background = statusOf[key] === "up" ? "var(--ok)" : "var(--bad)";
  });
}

/** deck 响应里的 services 先画占位/在线数，真正的健康探测在首屏后。 */
export function applyDeck(services) {
  const list = services || [];
  const note = document.getElementById("svc-note");
  if (note) note.textContent = `${list.filter((s) => s.group !== "外网").length} 项 · 点击直达`;
  const up = list.filter((s) => s.up !== null && s.up !== undefined);
  const el = document.getElementById("health");
  // 只在首屏占位「连接中…」时写占位；重新抓取时不能把已有健康点打回“未探测”。
  if (el && !up.length && /连接中/.test(el.textContent || "")) {
    el.innerHTML = '<span class="dot" style="background:var(--tx3)"></span>未探测';
    el.title = "还没有探测过各服务的状态";
  }
}

/** 重新抓取 deck 后重新探测健康点，并重置 3 秒兜底。 */
export function refreshHealth(services) {
  healthArmed = false;
  const p = paintHealth(services || []);
  armHealthFallback();
  return p;
}

export function palKey(e) {
  if (e.key === "Escape") closePal();
  if (e.key === "Enter") {
    const s = document.querySelector(".pi.sel");
    if (s) { const u = s.dataset.url; if (u) palGo(u); }
  }
}

/* 服务与工具区块（首屏后拉，不抢正在进行）。 */
export async function loadSvcBlock() {
  const body = document.getElementById("svcbody");
  const note = document.getElementById("svc-note");
  if (!body) return;
  try {
    const d = await api("/api/services", { silent: true });
    const all = (d.services || []).filter((x) => {
      const g = x.group || "";
      return g !== "外网" && g !== "媒体";
    });
    const ORDER = ["下载", "AI", "工具", "系统"];
    const byG = {};
    all.forEach((x) => { const g = x.group || "其他"; (byG[g] = byG[g] || []).push(x); });
    const gs = Object.keys(byG).sort((a, b) => {
      const ia = ORDER.indexOf(a), ib = ORDER.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    let html = "";
    for (const g of gs) {
      const items = byG[g];
      if (!items.length) continue;
      html += `<div style="margin:14px 0 6px;font-size:11px;letter-spacing:.08em;color:var(--tx3);text-transform:uppercase">${esc(g)} · ${items.length}</div>`;
      html += `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px">`;
      for (const x of items) {
        const u = x.url || "#";
        const mono = (x.mono || String(x.name || x.id || "?").slice(0, 1)).slice(0, 2);
        const col = x.color || "var(--tx3)";
        html += `<a href="${esc(u)}" target="_blank" rel="noopener" data-svc="${esc(x.key || x.id || "")}"
          style="display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line);border-radius:7px;background:var(--panel);text-decoration:none;overflow:hidden;min-height:46px">
          <span style="flex:none;width:26px;height:26px;border-radius:6px;background:${esc(col)};color:#fff;display:grid;place-items:center;font-size:11px;font-weight:600;line-height:1">${esc(mono)}</span>
          <span style="flex:1;min-width:0">
            <span style="display:block;font-size:12px;color:var(--tx);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(x.name || x.id)}</span>
            <span style="display:block;font-size:10.5px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc((x.desc || "").slice(0, 16))}</span>
          </span></a>`;
      }
      html += `</div>`;
    }
    const me = getMe();
    if (me && me.role === "admin") {
      const sysIdx = html.indexOf("系统 · ");
      const cardHtml = `<a href="/admin/users"
        style="display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line);border-radius:7px;background:var(--panel);text-decoration:none;overflow:hidden;min-height:46px">
        <span style="flex:none;width:26px;height:26px;border-radius:6px;background:#7c3aed;color:#fff;display:grid;place-items:center;font-size:11px;font-weight:600;line-height:1">管</span>
        <span style="flex:1;min-width:0">
          <span style="display:block;font-size:12px;color:var(--tx);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">用户管理</span>
          <span style="display:block;font-size:10.5px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">账号与可见内容</span>
        </span></a>`;
      if (sysIdx >= 0) {
        const close = html.indexOf("</div>", sysIdx);
        html = html.slice(0, close) + cardHtml + html.slice(close);
      } else {
        html += `<div style="margin:14px 0 6px;font-size:11px;letter-spacing:.08em;color:var(--tx3)">系统 · 1</div><div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px">${cardHtml}</div>`;
      }
    }
    const wrap = document.getElementById("svcblock") || body;
    if (!all.length) {
      if (wrap) wrap.hidden = true;
      body.innerHTML = "";
      if (note) note.textContent = "";
      return;
    }
    if (wrap) wrap.hidden = false;
    body.innerHTML = html || "";
    note && (note.textContent = all.length + " 项 · 点开即用");
    applyMyLinks(getData()?.my_links || []);
  } catch (e) {
    if (note) note.textContent = "取不到服务清单";
  }
}

export function applyMyLinks(links) {
  const body = document.getElementById("svcbody");
  if (!body || !(links || []).length) return;
  let extra = `<div style="margin:14px 0 6px;font-size:11px;letter-spacing:.08em;color:var(--tx3)">我的链接 · ${links.length}</div>`;
  extra += `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px">`;
  for (const L of links) {
    extra += `<a href="${esc(L.url)}" target="_blank" rel="noopener"
      style="display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line);border-radius:7px;background:var(--panel);text-decoration:none;overflow:hidden;min-height:46px">
      <span style="flex:none;width:26px;height:26px;border-radius:6px;background:#0ea5e9;color:#fff;display:grid;place-items:center;font-size:11px;font-weight:600">链</span>
      <span style="flex:1;min-width:0">
        <span style="display:block;font-size:12px;color:var(--tx);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(L.name || "")}</span>
        <span style="display:block;font-size:10.5px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(String(L.url || "").replace(/^https?:\/\//, "").slice(0, 24))}</span>
      </span></a>`;
  }
  extra += `</div>`;
  body.innerHTML += extra;
}

export async function paintFeed() {
  const wrap = document.getElementById("feedblock");
  const box = document.getElementById("feedbody");
  const note = document.getElementById("feed-note");
  if (!wrap || !box) return;
  const me = getMe();
  if (!me || me.role !== "admin") { wrap.hidden = true; return; }
  let d = null;
  try {
    d = await api("/api/team-feed", { silent: true });
  } catch (e) { wrap.hidden = true; return; }
  const dec = (d && d.decisions) || [];
  const cur = (d && d.current) || {};
  const todos = cur.todo || [];
  if (!dec.length && !cur.doing && !cur.blocked && !todos.length) { wrap.hidden = true; return; }
  wrap.hidden = false;
  const stamp = d && d.updated_at
    ? String(d.updated_at).replace("T", " ").replace("+00:00", " UTC").slice(0, 22)
    : "";
  if (note) note.textContent = dec.length + " 条决策 · 来自 team/" + (stamp ? (" · 更新于 " + stamp) : "");
  const row = (left, body, dim) =>
    '<div style="display:flex;gap:10px;padding:7px 11px;border-bottom:1px solid var(--line);font-size:12.5px;line-height:1.55">' +
    '<span style="flex:none;color:var(--tx3);font-size:11.5px;min-width:56px">' + esc(left) + '</span>' +
    '<span style="flex:1;min-width:0;color:' + (dim ? 'var(--tx3)' : 'var(--tx)') + '">' + body + '</span></div>';
  let h = '<div style="border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--panel)">';
  if (cur.doing) h += row("在做", esc(cur.doing), false);
  if (cur.blocked) h += row("阻塞", '<span style="color:var(--warn)">' + esc(cur.blocked) + "</span>", false);
  dec.forEach((x) => {
    const who = x.who ? '<span style="color:var(--tx3);font-size:11px;margin-left:6px">' + esc(x.who) + "</span>" : "";
    h += row(x.date || "", esc(x.title || "") + who, false);
  });
  h += "</div>";
  box.innerHTML = h;
}

export function scheduleSvcBlock() {
  const run = () => { loadSvcBlock(); };
  if (window.requestIdleCallback) requestIdleCallback(run, { timeout: 2000 });
  else setTimeout(run, 900);
}

export function scrollToServices() {
  const el = document.getElementById("svcblock");
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
}

function musicHref(href) {
  try { return new URL(href, location.origin || "http://deck.local").pathname === "/music"; }
  catch (e) { return false; }
}

function followLink(a, href) {
  const target = a.getAttribute("target") || "";
  if (target && target !== "_self") window.open(href, target);
  else if (location.assign) location.assign(href);
  else location.href = href;
}

async function openAppLink(a, href, hint) {
  try { if (!SSO_APPS.length) await loadSSOApps(); } catch (err) {}
  const svc = appOf(href, hint);
  const V = (getMe() && getMe().vault) || {};
  if (!svc || !V[svc]) { followLink(a, href); return; }
  await openApp(href, a.getAttribute("target") || "_self", svc);
}

export function mount() {
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPal(); }
  });
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented) return;
    if (e.button !== undefined && e.button !== 0) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a || a.hasAttribute("data-noapp")) return;
    const href = a.href || a.getAttribute("href") || "";
    if (!href) return;
    const hint = a.getAttribute("data-svc") || "";
    // 关键：默认动作必须在任何 await 之前同步阻止；否则浏览器已经导航走了。
    if (!musicHref(href) && !hint && !appOf(href)) return;
    e.preventDefault();
    if (musicHref(href)) { openMusic("recent"); return; }
    openAppLink(a, href, hint);
  });
}

export const actions = {
  "nav:services": () => scrollToServices(),
  "health:retry": () => { healthArmed = false; paintHealth([]); armHealthFallback(); },
  "palette:filter": () => renderPal(),
  "palette:key": (el, ev) => palKey(ev),
  "palette:open": (el) => { const u = el.dataset.url; if (u) palGo(u); },
};
