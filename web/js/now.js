// 「正在进行的」泳道、音乐视图、全库分页。
import { api } from "./api.js";
import { esc, pager } from "./dom.js";
import { PB, fmtBarTime } from "./player-state.js";

const fmtSpd = (b) => b >= 1e6 ? `${(b / 1e6).toFixed(1)} MB/s` : `${Math.round(b / 1e3)} KB/s`;
let NOW_ITEMS = [], NOW_TAB = "", NOW_FROM_DECK = false;
const lensOf = (x) => (x.kind === "download") ? "" :
  (x.lens || (x.src === "abs" ? "course" : (x.kind === "audio" ? "music" : "video")));

let MUSIC_TAB = "recent";
// idle = 还没请求；loading = 在途；done = 成功（可能空列表）；error = 失败。
// 只有显式用户动作才能把 idle/error 推进到 loading，nowTick() 永远不发请求。
let MUSIC_STATE = { recent: "idle", albums: "idle" };
let MUSIC_PROMISE = { recent: null, albums: null };
let MUSIC_CACHE = { recent: null, albums: null };
let LIB_ITEMS = { course: [], podcast: [] };
let LIB_TOTAL = { course: 0, podcast: 0 };
let LIB_OFF = { course: 0, podcast: 0 };
let LIB_LOADING = {};

export function apply(items) {
  NOW_ITEMS = items || [];
  NOW_FROM_DECK = true;
  nowTick();
}

/** 只有用户动作/写回后才走这里；首屏不调用。 */
export async function refresh({ force = false, silent = true } = {}) {
  const d = await api("/api/now" + (force ? "?force=1" : ""), { silent });
  NOW_ITEMS = d.items || [];
  NOW_FROM_DECK = true;
  nowTick();
  return NOW_ITEMS;
}

function musicItems(tab) {
  const d = MUSIC_CACHE[tab];
  return (d && Array.isArray(d.items)) ? d.items : [];
}

/**
 * 拉一次音乐列表；空结果和失败都落状态，绝不自动重试。
 * 并发调用共享同一个 in-flight 状态，避免连点打出多个请求。
 */
function ensureMusic(tab, { retry = false } = {}) {
  const key = tab === "albums" ? "albums" : "recent";
  if (retry && MUSIC_STATE[key] === "error") {
    MUSIC_STATE[key] = "idle";
    MUSIC_CACHE[key] = null;
  }
  if (MUSIC_STATE[key] === "done" || MUSIC_STATE[key] === "error") return Promise.resolve(MUSIC_CACHE[key]);
  if (MUSIC_PROMISE[key]) return MUSIC_PROMISE[key]; // 在途请求共享，连点不重复
  MUSIC_STATE[key] = "loading";
  MUSIC_PROMISE[key] = api("/api/music?filter=" + key, { silent: true })
    .then((d) => {
      MUSIC_CACHE[key] = d;
      MUSIC_STATE[key] = "done";
      return d;
    })
    .catch(() => {
      MUSIC_CACHE[key] = { items: [], error: "取不到音乐库" };
      MUSIC_STATE[key] = "error";
      return MUSIC_CACHE[key];
    })
    .finally(() => {
      MUSIC_PROMISE[key] = null;
      nowTick();
    });
  return MUSIC_PROMISE[key];
}

export async function openMusic(tab) {
  MUSIC_TAB = tab === "albums" ? "albums" : "recent";
  const box = document.getElementById("musicview");
  if (!box) return;
  box.classList.add("on");
  document.body.style.overflow = "hidden";
  await paintMusic({ retry: true }); // 打开抽屉是显式动作，失败后允许再试一次
}

export function closeMusic() {
  const box = document.getElementById("musicview");
  if (box) box.classList.remove("on");
  document.body.style.overflow = "";
}

export async function paintMusic({ retry = false } = {}) {
  const tab = MUSIC_TAB === "albums" ? "albums" : "recent";
  const body = document.getElementById("mv-body");
  const head = document.getElementById("mv-tabs");
  if (!body) return;
  if (head) {
    head.innerHTML = ["recent", "albums"].map((k) =>
      '<button class="tab' + (tab === k ? " on" : "") + '" data-action="now:music-tab" data-m="' + k + '">' +
      (k === "recent" ? "最近播放" : "专辑") + "</button>").join("");
  }
  body.innerHTML = '<div style="color:var(--tx3);padding:8px 2px">加载中…</div>';
  const d = await ensureMusic(tab, { retry });
  if (MUSIC_TAB !== tab) return; // 用户已经切到别的 tab，让后一次绘制接管
  if (MUSIC_STATE[tab] === "error") {
    body.innerHTML = '<div style="color:var(--tx3);padding:8px 2px">取不到音乐库 · ' +
      '<button class="btn" data-action="now:music-retry" data-m="' + esc(tab) + '" style="padding:3px 10px;font-size:11.5px">重试</button></div>';
    return;
  }
  const items = (d && Array.isArray(d.items)) ? d.items : [];
  if (!items.length) {
    body.innerHTML = '<div style="color:var(--tx3);padding:8px 2px">' + esc((d && d.error) || "这一格是空的") + "</div>";
    return;
  }
  body.innerHTML = items.map((it) => {
    const img = it.image_url
      ? '<img src="' + esc(it.image_url) + '" loading="lazy" data-fallback="1"><span class="fb" style="display:none">' + esc((it.title || "?")[0] || "?") + "</span>"
      : '<span class="fb">' + esc((it.title || "?")[0] || "?") + "</span>";
    const dur = it.dur ? fmtBarTime(it.dur) : "";
    if (it.is_album) {
      return '<div class="nc" title="' + esc(it.title) + '"><div class="nc-a">' + img + '</div>' +
        '<div class="nc-b"><div class="t">' + esc(it.title) + "</div>" +
        '<div class="s">' + esc(it.sub || "") + (dur ? (" · " + dur) : "") + "</div></div></div>";
    }
    return '<a class="nc" href="#" data-action="player:play-music" data-ref="' + esc(it.id) + '" data-title="' + esc(it.title) + '" title="' + esc(it.title) + '">' +
      '<div class="nc-a">' + img + '<button class="rplay" title="播放">▶</button></div>' +
      '<div class="nc-b"><div class="t">' + esc(it.title) + "</div>" +
      '<div class="s">' + esc(it.sub || "") + (dur ? (" · " + dur) : "") + "</div></div></a>";
  }).join("");
}

function showResumeBar(m) {
  PB.resume = { src: m.src, ref: m.ref, ep: m.ep || "", title: m.title || "", sub: m.sub || "" };
  PB.resumePos = m.pos || 0;
  PB.resumeDur = m.dur || 0;
  PB.sub = m.sub || "";
  const rbt = document.getElementById("rbt");
  const rbs = document.getElementById("rbs");
  if (rbt) rbt.textContent = m.title || "最近在听";
  if (rbs) rbs.textContent = (m.pos > 0 ? `最近在听 ${fmtBarTime(m.pos)}` : "最近在听") + " · 点 ▶ 接着播";
  const bar = document.getElementById("rbar");
  if (bar) bar.classList.add("on");
  document.body.classList.add("rb-on");
  const total = document.getElementById("rb-total");
  if (total && m.dur) total.textContent = fmtBarTime(m.dur);
  PB.resumeShown = true;
}

function paintNowMusic(box) {
  box.style.display = "block";
  if (MUSIC_STATE.recent === "error") {
    box.innerHTML = '<div style="color:var(--tx3);padding:6px 2px">取不到播放记录 · ' +
      '<button class="btn" data-action="now:music-retry" style="padding:3px 10px;font-size:11.5px">重试</button></div>';
    return;
  }
  if (MUSIC_STATE.recent !== "done") {
    box.innerHTML = '<div style="color:var(--tx3);padding:6px 2px">加载中…</div>';
    return;
  }
  const items = musicItems("recent").map((x) => ({
    kind: "audio", src: "emby", ref: x.id, ep: "",
    title: x.title, sub: x.sub, pos: 0, dur: x.dur || 0,
    image_url: x.image_url, tag: "音乐", lens: "music", deep_link: "",
  }));
  if (!items.length) {
    box.innerHTML = '<div style="color:var(--tx3);padding:6px 2px">没有在听的音乐 · ' +
      '<a href="/music" target="_blank" rel="noopener">去听歌</a></div>';
    return;
  }
  box.innerHTML = items.map((x, i) => {
    const on = (PB.src === "emby" && String(PB.ref) === String(x.ref)) ? " background:var(--panel2);" : "";
    const d = x.dur ? fmtBarTime(x.dur) : "";
    return `<div class="mrow" data-action="player:play-music" data-src="${esc(x.src)}" data-ref="${esc(x.ref)}"
      data-title="${esc(x.title || "")}" data-t="${esc(x.title || "")}" data-sub="${esc(x.sub || "")}"
      style="display:flex;align-items:center;gap:10px;height:46px;padding:0 8px;border-bottom:1px solid var(--line);cursor:pointer;${on}">
      <span style="width:18px;color:var(--tx3);font-size:11px;text-align:right;flex:none">${i + 1}</span>
      <span style="flex:1;min-width:0">
        <span style="display:block;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(x.title || "")}</span>
        <span style="display:block;font-size:11px;color:var(--tx3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(x.sub || "")}</span>
      </span>
      <span style="color:var(--tx3);font-size:11px;flex:none">${d}</span>
    </div>`;
  }).join("");
}

export function nowTick() {
  document.querySelectorAll("#nowtabs .tab").forEach((el) =>
    el.classList.toggle("on", (el.dataset.tab || "") === NOW_TAB));
  const box = document.getElementById("nowbar");
  if (!box) return;
  const FULL = false;
  const isMusicTab = (NOW_TAB === "music");
  if (isMusicTab) {
    const tint = musicItems("recent").length;
    const note = document.getElementById("now-note");
    if (note) {
      note.textContent = MUSIC_STATE.recent === "loading" ? "正在读取播放记录"
        : MUSIC_STATE.recent === "error" ? "取不到播放记录"
        : (tint ? `最近播放 ${tint} 首` : "还没有播放记录");
    }
    paintNowMusic(box);
    return;
  }
  let items;
  if (!NOW_TAB) {
    items = NOW_ITEMS.filter((x) => lensOf(x) !== "music")
      .sort((a, b) => (Number(b.last || 0)) - (Number(a.last || 0)))
      .slice(0, 3);
  } else {
    items = NOW_ITEMS.filter((x) => lensOf(x) === NOW_TAB);
  }
  const tint = !NOW_TAB ? items.length : NOW_ITEMS.filter((x) => lensOf(x) === NOW_TAB).length;
  const note = document.getElementById("now-note");
  if (note) {
    note.textContent = !NOW_TAB ? (tint ? `最近 ${tint} 件` : "这一格还空着——用嘴开始")
      : (tint ? `${tint} 件挂起的事` : "这一格还空着——用嘴开始");
  }
  if (tint === 0 && NOW_TAB && !FULL) {
    const EMPTY = {
      book: ["暂时没有在读的书", "https://book.tinyseven.cc:7777/reader/library", "去书架"],
      course: ["暂时没有在听的课", "https://audiobook.tinyseven.cc:7777/ting/", "去听课"],
      podcast: ["暂时没有在听的播客", "https://audiobook.tinyseven.cc:7777/pod/", "去播客"],
      video: ["没有看到一半的片子", "https://emby.tinyseven.cc:7777/web/index.html#!/movies", "去 Emby"],
      music: ["没有在听的音乐", "/music", "去听歌"],
    };
    const e = EMPTY[NOW_TAB] || ["这一格还空着", "#", "看看"];
    box.innerHTML = '<div style="color:var(--tx3);font-size:12.5px;padding:6px 2px">' +
      e[0] + ' · <a href="' + e[1] + '" target="_blank" rel="noopener">' + e[2] + "</a></div>";
    return;
  }
  box.style.display = "";
  box.innerHTML = items.map((x) => {
    const isBook = x.unit === "percent";
    const pctw = x.kind === "download"
      ? Math.round((x.pos || 0) * 100)
      : isBook ? Math.round(Math.min(100, x.pos || 0))
      : (x.dur > 0 ? Math.round(Math.min(100, (x.pos || 0) / x.dur * 100)) : 0);
    const where = x.kind === "download"
      ? `${pctw}% · ${fmtSpd(x.dl_speed || 0)}`
      : isBook ? `读到 ${pctw}%`
      : (x.pos > 0 ? `听到/看到 ${fmtBarTime(x.pos)}` : "从头");
    const img = x.image_url
      ? `<img src="${esc(x.image_url)}" loading="lazy" data-fallback="1"><span class="fb" style="display:none">${esc((x.title || "?").slice(0, 2))}</span>`
      : `<span class="fb">${esc((x.title || "?").slice(0, 2))}</span>`;
    const play = x.kind === "audio" && x.src && x.ref
      ? `<button class="rplay" title="接着播" data-action="player:open" data-src="${esc(x.src)}" data-ref="${esc(x.ref)}" data-ep="${esc(x.ep || "")}"
           data-t="${esc(x.title || "")}" data-s="${esc(x.sub || "")}" data-p="${x.pos || 0}">▶</button>` : "";
    const bar = pctw > 0 ? `<div class="nb"><i style="width:${pctw}%"></i></div>` : "";
    const inner = `<div class="nc-a"><span class="tag">${esc(x.tag || "")}</span>${img}${play}${bar}</div>
      <div class="nc-b"><div class="t">${esc(x.title || "未命名")}</div>
        <div class="s">${esc(x.sub || "")}${x.sub && where ? " · " : ""}${esc(where)}</div></div>`;
    return x.deep_link
      ? `<a class="nc" href="${esc(x.deep_link)}" target="_blank" rel="noopener" title="${esc(x.title || "")}">${inner}</a>`
      : `<div class="nc" title="${esc(x.title || "")}">${inner}</div>`;
  }).join("") + (FULL && (LIB_ITEMS[NOW_TAB] || []).length < (LIB_TOTAL[NOW_TAB] || 0)
    ? pager({ loaded: (LIB_ITEMS[NOW_TAB] || []).length, total: LIB_TOTAL[NOW_TAB] || 0, hasMore: true, action: "pager:more" })
    : "") || '<div style="color:var(--tx3);font-size:12.5px;padding:4px 2px">现在没有挂起的事——问一句，或点歌听点什么。</div>';
}

export async function loadLibrary(lane, more) {
  if (LIB_LOADING[lane]) return;
  if (!more && LIB_ITEMS[lane] && LIB_ITEMS[lane].length) return;
  LIB_LOADING[lane] = true;
  try {
    const off = more ? (LIB_OFF[lane] || 0) : 0;
    const d = await api(`/api/library?lane=${lane}&offset=${off}&limit=24`, { silent: true });
    const got = d.items || [];
    LIB_ITEMS[lane] = more ? (LIB_ITEMS[lane] || []).concat(got) : got;
    LIB_TOTAL[lane] = d.total || 0;
    LIB_OFF[lane] = (LIB_ITEMS[lane] || []).length;
  } catch (e) {}
  LIB_LOADING[lane] = false;
  nowTick();
}

export const actions = {
  "now:tab": (el) => {
    const tab = el.dataset.tab || "";
    NOW_TAB = (NOW_TAB === tab) ? "" : tab;
    nowTick();
    // 只有用户点 tab 才触发首次加载；失败/空结果不会在这里自动重试。
    if (NOW_TAB === "music" && MUSIC_STATE.recent === "idle") ensureMusic("recent");
    if (NOW_TAB === "music" && !PB.src && !PB.resumeShown) {
      const m = NOW_ITEMS.find((x) => lensOf(x) === "music");
      if (m) showResumeBar(m);
    }
  },
  "now:music-close": () => closeMusic(),
  "now:music-tab": (el) => { MUSIC_TAB = el.dataset.m === "albums" ? "albums" : "recent"; paintMusic(); },
  "now:music-retry": (el) => {
    const tab = el.dataset.m === "albums" ? "albums" : "recent";
    ensureMusic(tab, { retry: true }).then(() => { if (MUSIC_TAB === tab) paintMusic(); });
  },
  "pager:more": (el) => { const lane = el.dataset.lane || NOW_TAB; if (lane) loadLibrary(lane, true); },
};

export function mount() {
  // 事件全部走 mountActions；音乐首次加载只在用户动作/打开抽屉时发生。
}
