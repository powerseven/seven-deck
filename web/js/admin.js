// 账号菜单、切换用户、成员管理、通知中心。
import { api } from "./api.js";
import { esc, toast, confirmDialog, closeModal, openModal } from "./dom.js";
import { getMe, refresh } from "./deck.js";

let SU = { emby: [], abs: [] };
let NOTIF = { events: [], unread: 0, watching: true };

export async function openUsers() {
  openModal("uov");
  try { SU = await api("/api/service-users", { silent: true }); } catch (e) { SU = { emby: [], abs: [] }; }
  renderUsers();
}
export function closeUsers() { closeModal("uov"); }

export async function openSwitch() {
  const box = document.getElementById("slist");
  if (box) box.innerHTML = '<div style="padding:10px;color:var(--tx3);font-size:12px">读取中…</div>';
  openModal("sov");
  let rows = [];
  try {
    const d = await api("/api/sessions", { silent: true });
    rows = d.sessions || [];
  } catch (e) {}
  if (!box) return;
  box.innerHTML = rows.length ? rows.map((u) => `
    <div class="pi ${u.active ? "sel" : ""}" style="padding:10px 11px" ${u.active ? "" : `data-action="admin:switch" data-id="${esc(u.id)}"`}>
      <span class="lg" style="background:linear-gradient(135deg,var(--acc),#9a6bff)">${esc((u.name || "?").slice(0, 1))}</span>
      <span style="flex:1">${esc(u.name)}${u.role === "admin" ? ' <span style="color:var(--tx3);font-size:11px">管理员</span>' : ""}</span>
      ${u.active ? '<span style="font-size:11px;color:var(--ok)">当前</span>' : '<span style="font-size:11px;color:var(--tx3)">切换</span>'}
    </div>`).join("")
    : '<div style="padding:10px;color:var(--tx3);font-size:12px">这台设备只记住了当前这个人。点「添加成员」登录另一个账号，以后就能一键切换。</div>';
}
export function closeSwitch() { closeModal("sov"); }

export async function switchUser(id) {
  try {
    await api("/api/switch", { method: "POST", body: { id }, silent: true });
    location.reload();
  } catch (e) {
    toast("切不过去：这个人还没在这台设备上登录过", { tone: "bad" });
  }
}
export async function logoutAll() {
  try { await api("/api/logout/all", { method: "POST", silent: true }); } catch (e) {}
  location.href = "/login";
}

export function paintAccMenu() {
  const box = document.getElementById("accMenu");
  if (!box) return;
  const me = getMe();
  const isAdmin = me && me.role === "admin";
  const item = (href, label, hint) =>
    '<a href="' + href + '" style="display:flex;align-items:center;gap:8px;padding:9px 11px;'
    + 'border:1px solid var(--line);border-radius:8px;background:var(--panel);'
    + 'text-decoration:none;color:var(--tx);font-size:13px">'
    + '<span style="flex:1">' + label + '</span>'
    + '<span style="color:var(--tx3);font-size:11px">' + hint + "</span></a>";
  let h = "";
  if (me && me.name) {
    h += '<div style="display:flex;align-items:center;gap:8px;padding:2px 2px 9px;'
      + 'font-size:12.5px;color:var(--tx3);border-bottom:1px solid var(--line);margin-bottom:4px">当前账号'
      + '<b style="color:var(--tx);font-weight:600">' + esc(me.name)
      + (me.role === "admin" ? " · 管理员" : "") + "</b></div>";
  }
  h += item("/admin/users", isAdmin ? "用户管理" : "个人设置", isAdmin ? "成员 / 我自己 / 绑定 / 显示" : "账号 / 绑定 / 显示");
  h += '<button data-action="admin:logout" style="width:100%;text-align:left;'
    + 'padding:9px 11px;border:1px solid var(--line);border-radius:8px;'
    + 'background:var(--panel);color:#e0574a;font-size:13px;cursor:pointer">注销</button>';
  box.innerHTML = h;
}

export async function openAccount() {
  openModal("aov");
  try { paintAccMenu(); } catch (e) {}
}
export function closeAccount() { closeModal("aov"); }

async function renderUsers() {
  let us = [];
  try { us = (await api("/api/users", { silent: true })).users || []; } catch (e) { return; }
  const opt = (list, sel) => (list || []).map((o) =>
    `<option value="${esc(o.id)}" ${o.id === sel ? "selected" : ""}>${esc(o.name)}</option>`).join("");
  const box = document.getElementById("ulist");
  if (!box) return;
  box.innerHTML = us.map((u) => `
    <div style="border:1px solid var(--line);border-radius:11px;padding:10px 12px;margin-bottom:9px;background:var(--panel2)">
      <div style="display:flex;align-items:center;gap:9px">
        <strong style="font-weight:500">${esc(u.name)}</strong>
        ${u.role === "admin" ? '<span style="font-size:10.5px;color:var(--acc2);border:1px solid var(--line2);border-radius:5px;padding:0 6px">管理员</span>' : ""}
        <button class="btn no" style="margin-left:auto;padding:3px 10px" data-action="admin:delete-user" data-id="${esc(u.id)}" data-name="${esc(u.name)}">删除</button>
      </div>
      <div class="u-grid">
        <div>
          <div style="color:var(--tx3);font-size:10.5px;margin-bottom:3px">Emby 账号</div>
          <select id="b-emby-${esc(u.id)}" aria-label="Emby 账号" style="width:100%;background:var(--panel);border:1px solid var(--line2);border-radius:8px;color:var(--tx);padding:6px 8px;font-family:inherit">
            <option value="">管理员缺省（自己看）</option>${opt(SU.emby, (u.bindings || {}).emby)}</select>
        </div>
        <div>
          <div style="color:var(--tx3);font-size:10.5px;margin-bottom:3px">ABS 账号</div>
          <select id="b-abs-${esc(u.id)}" aria-label="ABS 账号" style="width:100%;background:var(--panel);border:1px solid var(--line2);border-radius:8px;color:var(--tx);padding:6px 8px;font-family:inherit">
            <option value="">管理员缺省（自己看）</option>${opt(SU.abs, (u.bindings || {}).abs)}</select>
        </div>
        <div>
          <div style="color:var(--tx3);font-size:10.5px;margin-bottom:3px">重设密码（可留空；≥8 位，重置后此人所有设备会退出）</div>
          <div style="display:flex;gap:6px">
            <input id="p-${esc(u.id)}" type="password" placeholder="新密码" autocomplete="new-password" aria-label="重置后的新密码"
              style="flex:1;min-width:0;background:var(--panel);border:1px solid var(--line2);border-radius:8px;color:var(--tx);padding:6px 8px;font-family:inherit">
            <button class="btn" style="padding:5px 9px" data-action="admin:save-user" data-id="${esc(u.id)}">保存</button>
          </div>
        </div>
      </div>
    </div>`).join("");
}

async function saveUser(uid) {
  const bindings = {
    emby: document.getElementById("b-emby-" + uid)?.value || "",
    abs: document.getElementById("b-abs-" + uid)?.value || "",
  };
  const pw = document.getElementById("p-" + uid)?.value || "";
  const body = { bindings };
  if (pw) body.password = pw;
  try {
    await api("/api/users/" + uid, { method: "PATCH", body, silent: true });
  } catch (e) {
    toast("保存失败：" + (e.hint || e.code || "未知"), { tone: "bad" });
    return;
  }
  toast(pw ? "已保存；此人的旧登录已全部退出" : "已保存");
  const p = document.getElementById("p-" + uid);
  if (p) p.value = "";
  refresh().then(() => renderUsers()).catch(() => {});
}

async function addMember() {
  const name = document.getElementById("nuName").value.trim();
  const pass = document.getElementById("nuPass").value;
  if (!name || !pass) { toast("姓名和密码都要填", { tone: "warn" }); return; }
  try {
    await api("/api/users", { method: "POST", body: { name, password: pass }, silent: true });
  } catch (e) {
    toast("添加失败：" + (e.hint || e.code || "未知"), { tone: "bad" });
    return;
  }
  toast("已添加 " + name);
  document.getElementById("nuName").value = "";
  document.getElementById("nuPass").value = "";
  renderUsers();
}

async function delUser(uid, name) {
  if (!(await confirmDialog({ title: "删除成员", message: "删除成员「" + name + "」？这个人就登不进 deck 了（应用的账号不受影响）。", danger: true }))) return;
  try {
    await api("/api/users/" + uid, { method: "DELETE", silent: true });
  } catch (e) {
    toast("删除失败：" + (e.hint || e.code || "未知"), { tone: "bad" });
    return;
  }
  toast("已删除");
  renderUsers();
}

async function logout() {
  try { await api("/api/logout", { method: "POST", silent: true }); } catch (e) {}
  location.href = "/login";
}

export function paintBell() {
  const b = document.getElementById("bellBadge");
  if (!b) return;
  if (NOTIF.unread > 0) { b.hidden = false; b.textContent = NOTIF.unread > 9 ? "9+" : NOTIF.unread; }
  else b.hidden = true;
}
function notifTime(ts) {
  const d = new Date(ts), now = new Date();
  const hm = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  return d.toDateString() === now.toDateString() ? hm : (d.getMonth() + 1) + "-" + d.getDate() + " " + hm;
}
export function paintNotif() {
  const el = document.getElementById("notifPanel");
  if (!el) return;
  if (!NOTIF.events.length) {
    el.innerHTML = '<div style="padding:20px;text-align:center;color:var(--tx3);font-size:12px">'
      + (NOTIF.watching ? "暂时没有新动静" : "巡检已关闭（WATCH_OFF）") + "</div>";
    return;
  }
  el.innerHTML = NOTIF.events.map((e) => {
    const color = e.severity === "warn" ? "warn" : e.severity === "ok" ? "ok" : "acc";
    return `<div class="notif-i">
      <span class="nd" style="background:var(--${color})"></span>
      <div style="min-width:0">
        <div class="nt">${esc(e.title)}</div>
        ${e.body ? `<div class="nb">${esc(e.body)}</div>` : ""}
      </div>
      <span class="ntime">${notifTime(e.ts)}</span>
    </div>`;
  }).join("");
}
export async function loadNotifs() {
  if (document.hidden) return;
  try {
    const d = await api("/api/notifications", { silent: true });
    NOTIF = { events: [], unread: 0, watching: true, ...(d || {}) };
    paintBell();
    const panel = document.getElementById("notifPanel");
    if (panel && !panel.hidden) paintNotif();
  } catch (e) {}
}
export function openNotif() {
  const el = document.getElementById("notifPanel");
  if (!el) return;
  if (!el.hidden) { el.hidden = true; return; }
  paintNotif();
  el.hidden = false;
  if (NOTIF.unread > 0) {
    api("/api/notifications/read", { method: "POST", silent: true })
      .then(() => { NOTIF.unread = 0; paintBell(); }).catch(() => {});
  }
}

export function mount() {
  setInterval(loadNotifs, 60000);
  document.addEventListener("click", (ev) => {
    const el = document.getElementById("notifPanel");
    if (!el || el.hidden) return;
    if (el.contains(ev.target) || (ev.target.closest && ev.target.closest("#btnBell"))) return;
    el.hidden = true;
  });
}

export const actions = {
  "admin:notifications": () => openNotif(),
  "admin:account": () => openAccount(),
  "admin:add-member": () => addMember(),
  "admin:save-user": (el) => saveUser(el.dataset.id),
  "admin:delete-user": (el) => delUser(el.dataset.id, el.dataset.name),
  "admin:switch": (el) => switchUser(el.dataset.id),
  "admin:logout": () => logout(),
  "admin:logout-all": () => logoutAll(),
};
