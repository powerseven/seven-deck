// 最近在听 / 续播账 / 进度写回。只依赖 player-state 与 api，不反向 import player。
import { api } from "./api.js";
import { PB, getAudio } from "./player-state.js";

let onSaved = null;

export function setOnSaved(fn) { onSaved = fn; }

function rbPos() {
  return (PB.tracks[PB.ti]?.arr || 0) + (getAudio().currentTime || 0);
}

export async function recPlay(it) {
  if (!it || !it.ref) return;
  try {
    await api("/api/player/history", {
      method: "POST", silent: true,
      body: { src: it.src, ref: it.ref, ep: it.ep || "", title: it.title || "", sub: it.sub || "" },
    });
    await loadHist();
  } catch (e) {}
}

export async function loadHist() {
  try {
    const d = await api("/api/player/history?limit=30", { silent: true });
    PB.hist = d.items || [];
  } catch (e) { PB.hist = []; }
  return PB.hist;
}

export async function beat(finalPos, done) {
  if (!PB.ref) return;
  const it = PB.queue[PB.qi] || {};
  const body = {
    src: PB.src, ref: PB.ref, ep: PB.ep || "",
    position: Math.round(finalPos ?? rbPos()), duration: Math.round(PB.total || 0),
    title: it.title || "", sub: it.sub || "", done: !!done,
  };
  try { await api("/api/player/position", { method: "POST", body, silent: true }); } catch (e) {}
}

/** 暂停/播完时通知外层刷新「正在进行」；不要在 15 秒心跳里调用。 */
export function notifySaved() { if (onSaved) onSaved(); }

export async function rbSave(finalPos) {
  if (PB.src !== "abs" || !PB.sync) return;
  const body = { position: Math.round(finalPos ?? rbPos()), duration: Math.round(PB.total || 0), episode: PB.ep };
  try {
    await api(`/api/player/${PB.src}/${encodeURIComponent(PB.ref)}/progress`, {
      method: "POST", body, silent: true,
    });
  } catch (e) {}
}

/** 页面进来问一次最后播到哪；只记账，不摆条、不自动播。 */
export async function loadResume() {
  try {
    const d = await api("/api/player/resume", { silent: true });
    const x = d.item;
    if (!(x && x.pos > 0 && x.ref)) return;
    PB.resume = { src: x.src, ref: x.ref, ep: x.ep || "", title: x.title || "", sub: x.sub || "" };
    PB.resumePos = x.pos || 0;
    PB.resumeDur = x.dur || 0;
  } catch (e) {}
}

export function mount() {
  window.addEventListener("pagehide", () => {
    const AUD = getAudio();
    if (PB.sync && !AUD.paused && PB.ref) {
      const body = JSON.stringify({ position: Math.round(rbPos()), duration: Math.round(PB.total || 0), episode: PB.ep });
      try {
        navigator.sendBeacon(`/api/player/${PB.src}/${encodeURIComponent(PB.ref)}/progress`,
          new Blob([body], { type: "application/json" }));
      } catch (e) {}
    }
    if (!AUD.paused && PB.ref) {
      const it = PB.queue[PB.qi] || {};
      const body = JSON.stringify({
        src: PB.src, ref: PB.ref, ep: PB.ep || "",
        position: Math.round(rbPos()), duration: Math.round(PB.total || 0),
        title: it.title || "", sub: it.sub || "",
      });
      try { navigator.sendBeacon("/api/player/position", new Blob([body], { type: "application/json" })); } catch (e) {}
    }
  });
}
