// deck 数据与首屏：全页只在这里发一次 deck 请求。
import { api, UnauthorizedError } from "./api.js";
import { esc } from "./dom.js";

let DATA = null;
let ME = null;
let VIS = {};

export const getData = () => DATA;
export const getMe = () => ME;
export const getVisibility = () => VIS || {};

export function applyModules(mods) {
  if (!Array.isArray(mods)) return; // 拿不到就不动，别把页面弄空
  const has = (m) => mods.indexOf(m) >= 0;
  const kill = (id) => {
    const el = document.getElementById(id);
    if (el && el.parentNode) el.parentNode.removeChild(el);
  };
  if (!has("now")) kill("mod-now");
  if (!has("bookshelf")) kill("mod-shelf");
  if (!has("services")) kill("svcblock");
  if (!has("ask")) kill("mod-ask");
  if (!has("brief")) kill("mod-brief");
  if (!has("music")) {
    kill("musicview");
    const mt = document.querySelector('#nowtabs .tab[data-tab="music"]');
    if (mt && mt.parentNode) mt.parentNode.removeChild(mt);
    const chip = [...document.querySelectorAll(".chip")].find((c) => /听首歌/.test(c.textContent || ""));
    if (chip && chip.parentNode) chip.parentNode.removeChild(chip);
  }
}

export function renderBrief(d) {
  const b = (d && d.brief) || {};
  const lead = document.getElementById("lead");
  if (lead) lead.textContent = b.lead ?? "";
  const bmeta = document.getElementById("bmeta");
  if (bmeta) bmeta.textContent = "生成于 " + String(b.generated_at || "").slice(11, 16) + " · " + (b.headline || "");
  const list = document.getElementById("blist");
  if (list) {
    list.innerHTML = (b.items || []).map((i) => `
    <li class="${esc(i.severity || "")}">
      <span class="b"></span>
      <span>${esc(i.text)}${i.evidence ? `<span class="ev">${esc(i.evidence)}</span>` : ""}</span>
    </li>`).join("") || '<li class="ok"><span class="b"></span><span>没有需要处理的事</span></li>';
  }
  const foot = document.getElementById("footmeta");
  if (foot) {
    const meta = (d && d.meta) || {};
    foot.textContent = "快照 " + ((b.generated_at) ? String(b.generated_at).replace("T", " ") : "—") +
      (meta.cached ? " · 缓存" : " · 实时");
  }
}

/** 唯一首屏入口：一次 deck 请求；返回响应（失败返回 null）。 */
export async function bootstrap({ force = false, silent = false } = {}) {
  let d;
  try {
    d = await api("/api/deck" + (force ? "?force=1" : ""), { silent });
  } catch (e) {
    if (e instanceof UnauthorizedError) return null;
    const lead = document.getElementById("lead");
    if (lead) lead.textContent = "读取失败：" + (e && e.message ? e.message : e);
    return null;
  }
  DATA = d || {};
  ME = DATA.user || null;
  VIS = DATA.visibility || {};
  applyModules(VIS.modules);
  renderBrief(DATA);
  return DATA;
}

export function refresh() {
  return bootstrap({ force: true });
}
