// 页面内播放器：播放条、队列、歌词、播放控制。
import { api } from "./api.js";
import { esc } from "./dom.js";
import { PB, getAudio, fmtBarTime } from "./player-state.js";
import { recPlay, loadHist, beat, rbSave, notifySaved } from "./player-session.js";

function rbPos() { return (PB.tracks[PB.ti]?.arr || 0) + (getAudio().currentTime || 0); }

export function rbOpen(title, sub) {
  document.getElementById("rbt").textContent = title || "播放";
  PB.sub = sub || "";
  document.getElementById("rbs").textContent = PB.sub;
  document.getElementById("rbar").classList.add("on");
  document.body.classList.add("rb-on");
}

export function rbClose() {
  const AUD = getAudio();
  AUD.pause(); AUD.removeAttribute("src"); AUD.load();
  PB.tracks = []; PB.sync = false;
  document.getElementById("rbar").classList.remove("on");
  document.body.classList.remove("rb-on");
  document.getElementById("rbQ").hidden = true;
  document.getElementById("rbLyr").hidden = true;
  document.getElementById("rbHist").hidden = true;
}

export function rbPaint() {
  const AUD = getAudio();
  document.getElementById("rb-play").textContent = AUD.paused ? "▶" : "❚❚";
  const n = document.getElementById("rb-n");
  if (PB.queue.length > 1) { n.textContent = PB.queue.length; n.hidden = false; }
  else n.hidden = true;
  paintQueue();
}

function qData(btn) {
  return { src: btn.dataset.src, ref: btn.dataset.ref, ep: btn.dataset.ep || "",
    title: btn.dataset.t || btn.dataset.title || "", sub: btn.dataset.s || "" };
}

/** 点「正在进行」上的 ▶：手势内先播第 1 轨，再异步取轨道表。 */
export async function playerOpen(btn) {
  const AUD = getAudio();
  const all = [...document.querySelectorAll(".rplay")];
  const idx = all.indexOf(btn);
  PB.queue = (idx >= 0 ? all : [btn]).map(qData);
  PB.qi = Math.max(0, idx);
  const it = PB.queue[PB.qi];
  rbOpen(it.title, it.sub);
  document.getElementById("rbs").textContent = "取播放信息…";
  PB.tracks = [{ index: 1, dur: null, arr: 0, url: "" }];
  PB.total = 0;
  AUD.src = `/api/player/${it.src}/${encodeURIComponent(it.ref)}/1`;
  PB.pend = Number(btn.dataset.p || 0);
  AUD.load();
  AUD.play().catch(() => {});
  rbPaint();
  await loadItem(it, Number(btn.dataset.p || 0));
}

export async function loadItem(it, localPos) {
  try {
    const qs = it.ep ? `?episode=${encodeURIComponent(it.ep)}` : "";
    const d = await api(`/api/player/${it.src}/${encodeURIComponent(it.ref)}${qs}`, { silent: true });
    if (!d.ok || !(d.tracks || []).length) {
      document.getElementById("rbs").textContent = d.error || "这个条目播不了";
      return;
    }
    PB.tracks = d.tracks; PB.total = d.total || 0; PB.sync = !!d.can_sync;
    PB.src = it.src; PB.ref = it.ref; PB.ep = it.ep;
    document.getElementById("rb-total").textContent = fmtBarTime(d.total || 0);
    recPlay(it);
    loadLrc(it);
    let pos = d.current_sec || 0;
    if (localPos > pos) pos = localPos;
    let i = PB.tracks.findIndex((t) => pos >= (t.arr || 0) && pos < (t.arr || 0) + (t.dur || 0) + 1);
    if (i < 0) i = pos > 0 ? PB.tracks.length - 1 : 0;
    rbPlay(i, Math.max(0, pos - (PB.tracks[i].arr || 0)));
  } catch (e) {
    document.getElementById("rbs").textContent = "取不到播放信息（稍后再试）";
  }
}

export async function rbOpenItem(startAt) {
  const it = PB.queue[PB.qi];
  if (!it) { rbClose(); return; }
  rbOpen(it.title, it.sub);
  document.getElementById("rbs").textContent = "取播放信息…";
  await loadItem(it, startAt || 0);
}

export function startQueue(items, startAt) {
  if (!items || !items.length) return;
  PB.queue = items.map((x) => ({ src: x.src || "emby", ref: String(x.ref),
    ep: x.ep || "", title: x.title || "", sub: x.sub || "" }));
  PB.qi = 0;
  rbOpenItem(startAt || 0);
}

export function playMusicItem(mid, title, sub) {
  const AUD = getAudio();
  const it = { src: "emby", ref: mid, ep: "", title: title || "音乐", sub: sub || "" };
  rbOpen(it.title, it.sub);
  document.getElementById("rbs").textContent = "取播放信息…";
  PB.tracks = [{ index: 1, dur: null, arr: 0, url: "" }];
  PB.total = 0;
  AUD.src = "/api/player/emby/" + encodeURIComponent(mid) + "/1";
  PB.pend = 0;
  AUD.load();
  AUD.play().catch(() => {});
  rbPaint();
  loadItem(it, 0).catch(() => {}).then(() => {
    const rb = document.getElementById("rbs");
    if (rb) rb.textContent = it.sub ? (it.title + " · " + it.sub) : it.title;
  });
}

export async function toggleHist() {
  const box = document.getElementById("rbHist");
  const lyr = document.getElementById("rbLyr");
  lyr.hidden = true;
  if (!box.hidden) { box.hidden = true; return; }
  document.getElementById("rbQ").hidden = true;
  box.hidden = false;
  await loadHist();
  const rows = PB.hist.map((r) => `
    <div class="qi" data-action="player:history-item" data-src="${esc(r.src)}" data-ref="${esc(r.ref)}" data-ep="${esc(r.ep || "")}"
         data-t="${esc(r.title)}" data-s="${esc(r.sub || "")}">
      <span class="qt">${esc(r.title || r.ref)}</span>
      <span class="ht">${esc(r.sub || "")}</span>
      <span class="qs">${esc((r.ts || "").slice(5, 10))}</span>
    </div>`).join("");
  box.innerHTML = rows || '<div class="qi" style="cursor:default">还没放过什么。</div>';
}

export function setRbs() {
  const s = document.getElementById("rbs");
  if (PB.lrcOn && PB.lrc.length && PB.li >= 0) s.textContent = `♪ ${PB.lrc[PB.li][1]}`;
  else s.textContent = PB.sub;
}

export async function loadLrc(it) {
  PB.lrc = []; PB.li = -1;
  const btn = document.getElementById("rb-lyric");
  const box = document.getElementById("rbLyr");
  box.hidden = true; btn.hidden = true; box.innerHTML = "";
  if (!it || it.src !== "emby" || !it.ref) { setRbs(); return; }
  try {
    const d = await api(`/api/player/emby/${encodeURIComponent(it.ref)}/lyrics`, { silent: true });
    PB.lrc = d.lines || [];
    if (!PB.lrc.length) { setRbs(); return; }
    box.innerHTML = PB.lrc.map((ln, i) => `<div class="ly" data-l="${i}">${esc(ln[1] || " ")}</div>`).join("");
    PB.lrcOn = true;
    btn.hidden = false;
  } catch (e) {}
  setRbs();
}

export function lrcPaint() {
  if (!PB.lrc.length) return;
  const t = getAudio().currentTime || 0;
  let i = -1;
  for (let k = 0; k < PB.lrc.length; k++) { if (PB.lrc[k][0] <= t + 0.2) i = k; }
  if (i === PB.li) { setRbs(); return; }
  PB.li = i;
  setRbs();
  const box = document.getElementById("rbLyr");
  box.querySelectorAll(".ly.cur").forEach((el) => el.classList.remove("cur"));
  if (i < 0 || box.hidden) return;
  const row = box.querySelector(`.ly[data-l="${i}"]`);
  if (row) {
    row.classList.add("cur");
    box.scrollTop = Math.max(0, row.offsetTop - box.clientHeight / 2 + 20);
  }
}

export function rbNext() {
  if (PB.qi < PB.queue.length - 1) { rbSave(); PB.qi++; rbOpenItem(); }
}

export function rbPrev() {
  if (rbPos() > 3) { try { getAudio().currentTime = 0; } catch (e) {} return; }
  if (PB.qi > 0) { rbSave(); PB.qi--; rbOpenItem(); }
}

export function paintQueue() {
  const box = document.getElementById("rbQ");
  if (!box || box.hidden || !PB.queue.length) return;
  box.innerHTML = PB.queue.map((it, n) => `
    <div class="qi ${n === PB.qi ? "now" : ""}" data-action="player:queue-item" data-i="${n}">
      <span class="qq">${n + 1}</span>
      <span class="qt">${n === PB.qi ? "❚❚ " : ""}${esc(it.title || it.ref)}</span>
      <span class="qs">${it.src === "abs" ? "听课" : "音乐"}</span>
    </div>`).join("");
}

export function toggleQueue() {
  const box = document.getElementById("rbQ");
  box.hidden = !box.hidden;
  paintQueue();
}

export function rbPlay(i, offset) {
  const AUD = getAudio();
  if (!PB.tracks[i]) { rbClose(); return; }
  PB.ti = i;
  const t = PB.tracks[i];
  AUD.src = `/api/player/${PB.src}/${encodeURIComponent(PB.ref)}/${t.index}`;
  PB.pend = offset || 0;
  AUD.load();
  AUD.play().catch(() => {
    const s = document.getElementById("rbs");
    if (s) s.textContent = "浏览器拦了自动播——点左下 ▶ 开播";
  });
  rbPaint();
}

function seekCommit() {
  const AUD = getAudio();
  const rbSeek = document.getElementById("rb-seek");
  PB.drag = false;
  const absTor = Number(rbSeek.value) / 1000 * PB.total;
  let i = PB.tracks.findIndex((t) => absTor >= (t.arr || 0) && absTor < (t.arr || 0) + (t.dur || 0) + 1);
  if (i < 0) i = PB.tracks.length - 1;
  if (i === PB.ti) { try { AUD.currentTime = absTor - (PB.tracks[i].arr || 0); } catch (e) {} }
  else rbPlay(i, absTor - (PB.tracks[i].arr || 0));
  document.getElementById("rb-cur").textContent = fmtBarTime(absTor);
}

export const actions = {
  "player:open": (el, ev) => { ev.preventDefault(); ev.stopPropagation(); playerOpen(el); },
  "player:play-music": (el, ev) => {
    ev.preventDefault(); // 音乐条目是 <a href="#">，别让浏览器改 hash / 回到顶部
    playMusicItem(el.dataset.ref, el.dataset.title || el.dataset.t || "音乐", el.dataset.sub || el.dataset.s || "");
  },
  "player:toggle": () => {
    const AUD = getAudio();
    if (!AUD.currentSrc && PB.resume) {
      const r = PB.resume;
      PB.resume = null;
      document.getElementById("rbs").textContent = "取播放信息…";
      startQueue([r], PB.resumePos);
      return;
    }
    if (AUD.paused) AUD.play().catch(() => {}); else AUD.pause();
    rbPaint();
  },
  "player:prev": () => rbPrev(),
  "player:next": () => rbNext(),
  "player:queue": () => toggleQueue(),
  "player:history": () => toggleHist(),
  "player:lyrics": (el, ev) => {
    ev.stopPropagation();
    if (!PB.lrc.length) return;
    PB.lrcOn = !PB.lrcOn;
    document.getElementById("rbLyr").hidden = true;
    setRbs();
  },
  "player:lyrics-panel": () => {
    const box = document.getElementById("rbLyr");
    if (!PB.lrc.length || !PB.lrcOn) return;
    if (!box.hidden) { box.hidden = true; return; }
    document.getElementById("rbQ").hidden = true;
    document.getElementById("rbHist").hidden = true;
    box.hidden = false;
    lrcPaint();
  },
  "player:lyrics-close": () => { document.getElementById("rbLyr").hidden = true; },
  "player:close": () => rbClose(),
  "player:seek": () => { PB.drag = true; },
  "player:seek-commit": () => seekCommit(),
  "player:queue-item": (el) => {
    rbSave();
    PB.qi = Number(el.dataset.i);
    rbOpenItem();
    document.getElementById("rbQ").hidden = true;
  },
  "player:history-item": (el) => {
    document.getElementById("rbHist").hidden = true;
    startQueue([{ src: el.dataset.src, ref: el.dataset.ref, ep: el.dataset.ep || "",
      title: el.dataset.t || "", sub: el.dataset.s || "" }]);
  },
};

export function mount() {
  const AUD = getAudio();
  const rbSeek = document.getElementById("rb-seek");
  if (rbSeek) rbSeek.addEventListener("input", () => { PB.drag = true; });
  document.getElementById("rbLyr").addEventListener("click", () => {
    document.getElementById("rbLyr").hidden = true;
  });
  document.addEventListener("click", (ev) => {
    const q = document.getElementById("rbQ");
    if (!q || q.hidden) return;
    if (ev.target.closest(".qi")) return;
    if (ev.target.closest("#rbar")) return;
    q.hidden = true;
  });
  AUD.addEventListener("loadedmetadata", () => {
    if (PB.pend > 0) { try { AUD.currentTime = Math.min(PB.pend, (AUD.duration || 1e9)); } catch (e) {} }
    PB.pend = 0;
  });
  AUD.addEventListener("timeupdate", () => {
    const pos = rbPos();
    const el = document.getElementById("rb-seek");
    if (!PB.drag && PB.total > 0) el.value = Math.round(pos / PB.total * 1000);
    document.getElementById("rb-cur").textContent = fmtBarTime(pos);
    lrcPaint();
    if (PB.sync && Date.now() - PB.savedAt > 20000) { PB.savedAt = Date.now(); rbSave(); }
    if (PB.ref && Date.now() - PB.spotAt > 15000) { PB.spotAt = Date.now(); beat(); }
  });
  AUD.addEventListener("ended", async () => {
    if (PB.ti < PB.tracks.length - 1) { rbPlay(PB.ti + 1, 0); return; }
    const writes = [beat(PB.total, true)];
    if (PB.sync) writes.unshift(rbSave(PB.total));
    // 先等写回落地，再让外层 force 刷新 /api/now，避免读到旧进度（P2-B9）。
    await Promise.allSettled(writes);
    if (PB.qi < PB.queue.length - 1 && PB.queue.length > 1) rbNext();
    else rbPaint();
    notifySaved();
  });
  AUD.addEventListener("pause", async () => {
    const writes = [beat()];
    if (PB.sync) writes.unshift(rbSave());
    rbPaint();
    await Promise.allSettled(writes);
    notifySaved();
  });
}
