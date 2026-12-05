// 回复里带 /go 启动页链接时，倒数 5 秒自动开窗（decisions/0047 勘误 2）。
import { esc } from "./dom.js";

let AUTOGO = null;

export function stop() {
  if (AUTOGO) {
    clearInterval(AUTOGO.iv);
    if (AUTOGO.tip && AUTOGO.tip.remove) AUTOGO.tip.remove();
    AUTOGO = null;
  }
}

export function autoGo(reply, bubble) {
  stop();
  const m = /]\((\/go\?[^)\s]+)\)/.exec(String(reply || ""));
  if (!m || !bubble) return false;
  let target = "";
  try { target = new URLSearchParams(m[1].split("?")[1]).get("url") || ""; } catch (e) { return false; }
  if (!/^https?:\/\//.test(target)) return false;
  let n = 5;
  const tip = document.createElement("div");
  tip.className = "autogo";
  const paint = () => {
    tip.innerHTML = "⏱ <b>" + n + "</b> 秒后自动打开 " +
      esc(target.replace(/^https?:\/\//, "").replace(/\/$/, "")) +
      ' · <span class="lk" data-action="ask:autogo-stop">停住</span>';
  };
  paint();
  bubble.appendChild(tip);
  const iv = setInterval(() => {
    n--;
    if (n > 0) { paint(); return; }
    clearInterval(iv);
    const w = window.open(target, "_blank");
    tip.textContent = w ? "✓ 已自动打开" : "⏱ 自动打开被浏览器拦了——点上面的启动链接开。";
    AUTOGO = null;
  }, 1000);
  const a = bubble.querySelector('a[href^="/go"]');
  if (a) {
    a.addEventListener("click", () => {
      clearInterval(iv);
      tip.textContent = "⏸ 你自己点了链接，自动开取消";
      AUTOGO = null;
    });
  }
  AUTOGO = { iv, tip };
  return true;
}

export const actions = {
  "ask:autogo-stop": () => stop(),
};
