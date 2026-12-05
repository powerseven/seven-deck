// 播放器单例状态与纯格式化函数。Node 里 import 不创建 Audio（懒初始化）。

let _audio = null;

export function getAudio() {
  if (_audio) return _audio;
  if (typeof Audio === "undefined") throw new Error("Audio 在这个环境里不可用");
  _audio = new Audio();
  return _audio;
}

export const PB = {
  queue: [], qi: -1, tracks: [], ti: 0, total: 0, sync: false,
  src: "", ref: "", ep: "", savedAt: 0, drag: false, pend: 0,
  lrc: [], li: -1, hist: [], lrcOn: true, sub: "",
  spotAt: 0, resume: null, resumePos: 0, resumeDur: 0, resumeShown: false,
};

export const fmtDur = (s) => {
  if (!s || s <= 0) return "";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
  return h ? `${h} 小时 ${m} 分` : `${m} 分钟`;
};

export function rbFmt(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  const mm = `${m}:${String(x).padStart(2, "0")}`;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : mm;
}

export function fmtBarTime(s) {
  s = Math.round(s || 0);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  const mm = `${m}:${String(x).padStart(2, "0")}`;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : mm;
}

export function agoOf(ts) {
  if (!ts) return "";
  const s = Date.now() - new Date(ts.replace(" ", "T")).getTime();
  if (!(s > 0)) return "";
  const m = Math.floor(s / 60000);
  if (m < 1) return "刚刚";
  if (m < 60) return `${m} 分钟前`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} 小时前`;
  const d = Math.floor(h / 24);
  return d < 7 ? `${d} 天前` : ts.slice(5, 10);
}
