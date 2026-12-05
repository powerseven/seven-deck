// 提问、聊天、agents、建议芯片、写操作确认。
import { api } from "./api.js";
import { esc } from "./dom.js";
import { mdToHtml } from "./markdown.js";
import { autoGo } from "./autogo.js";
import { startQueue } from "./player.js";

let LAST_ASK = "";
let AGENTS = [];
let COMMON_OPEN = false;

const chatBox = () => document.getElementById("chat");

const COMMON_ASKS = [
  { q: "现在什么状态？", t: "现在什么状态" },
  { q: "继续上次的", t: "继续上次" },
  { q: "听点周杰伦", t: "听首歌" },
  { q: "搜一下 三体", t: "搜内容" },
  { q: "把 黑客帝国 标记为已看", t: "标记已看" },
  { q: "刚才改过什么？", t: "改过什么" },
];

const NEXT = {
  brief: ["我上次看到哪了", "谁挂了", "听点周杰伦"],
  resume: ["{t} 标记为已看", "听点周杰伦", "刚才改过什么"],
  search: ["收藏 {t}", "找 {t} 的片源", "我上次看到哪了"],
  play_music: ["来点 {a}", "我上次看到哪了", "刚才改过什么"],
  mark_watched: ["我上次看到哪了", "刚才改过什么"],
  mark_favorite: ["我上次看到哪了"],
  health: ["刚改过什么", "我上次看到哪了"],
  writes: ["现在什么状态", "我上次看到哪了"],
  services: ["谁挂了", "我上次看到哪了"],
};

export function addMsg(text, who, err) {
  const chat = chatBox();
  if (!chat) return null;
  chat.hidden = false;
  const div = document.createElement("div");
  div.className = "msg " + who + (err ? " err" : "");
  if (who === "bot" && !err) {
    div.className += " md";
    div.innerHTML = mdToHtml(text);
  } else {
    div.textContent = text;
  }
  chat.appendChild(div);
  while (chat.children.length > 120) chat.firstChild.remove();
  chat.scrollIntoView({ block: "nearest" });
  return div;
}

export function addCards(cards) {
  if (!cards || !cards.length) return;
  const chat = chatBox();
  if (!chat) return;
  const row = document.createElement("div");
  row.className = "cards";
  for (const c of cards) {
    const a = document.createElement("a");
    a.className = "card";
    a.href = c.deep_link || "#";
    a.target = "_blank";
    a.rel = "noopener";
    a.title = c.title + (c.subtitle ? " · " + c.subtitle : "");
    if (c.image_url) {
      const img = document.createElement("img");
      img.loading = "lazy";
      img.src = c.image_url;
      img.alt = c.title;
      img.setAttribute("data-fallback", "1");
      const fb = document.createElement("span");
      fb.className = "fb";
      fb.style.display = "none";
      fb.textContent = (c.title || "?")[0] || "?";
      a.appendChild(img);
      a.appendChild(fb);
    } else {
      a.classList.add("nocover");
    }
    const cap = document.createElement("div");
    cap.className = "cap";
    cap.textContent = c.title;
    a.appendChild(cap);
    row.appendChild(a);
  }
  chat.appendChild(row);
  while (chat.children.length > 120) chat.firstChild.remove();
  chat.scrollIntoView({ block: "nearest" });
}

export function showConfirm(token, summary) {
  const chat = chatBox();
  if (!chat) return;
  chat.hidden = false;
  const row = document.createElement("div");
  row.className = "confirm";
  row.dataset.token = token;
  row.innerHTML = '<button class="btn ok" data-action="ask:confirm-ok">确认执行</button>' +
    '<button class="btn no" data-action="ask:confirm-cancel">算了</button>';
  if (summary) row.title = String(summary);
  chat.appendChild(row);
}

export function syncAgents(agents) {
  AGENTS = agents || [];
  const sel = document.getElementById("askTarget");
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = '<option value="deck">deck 自己</option>';
  for (const a of AGENTS) {
    const o = document.createElement("option");
    o.value = a.key;
    o.textContent = a.label;
    sel.appendChild(o);
  }
  sel.hidden = !AGENTS.length;
  sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "deck";
}

function agentLabel(key) {
  const hit = AGENTS.find((a) => a.key === key);
  return hit ? hit.label : key;
}

export async function doAsk(text) {
  text = (text || "").trim();
  if (!text) return;
  const sel = document.getElementById("askTarget");
  const target = (sel && !sel.hidden && sel.value) ? sel.value : "deck";
  LAST_ASK = text;
  addMsg(text, "me");
  const inp = document.getElementById("ask");
  if (inp) inp.value = "";
  if (target !== "deck") { askAgent(text, target); return; }
  const thinking = addMsg("正在查…", "bot");
  let d;
  try {
    d = await api("/api/ask", { method: "POST", body: { text } });
  } catch (e) {
    if (thinking) thinking.remove();
    addMsg(e && e.message ? e.message : "没结果", "bot", true);
    return;
  }
  if (thinking) thinking.remove();
  const bub = addMsg(d.reply || d.error || "没结果", "bot", !d.ok);
  if (d.reply) autoGo(d.reply, bub);
  addCards(d.cards);
  if (d.kind) addNextChips(d.kind, d.cards, d.player);
  if (d.pending) showConfirm(d.pending, d.summary);
  if (d.player && d.player.items) startQueue(d.player.items, (d.player.items[0].pos) || 0);
}

export async function askAgent(text, agent) {
  const div = addMsg("正在问 " + agentLabel(agent) + "…", "bot");
  let r;
  try {
    r = await api("/api/agents/chat", { method: "POST", body: { text, agent }, raw: true, silent: true });
  } catch (e) {
    if (div) { div.textContent = e && e.message ? e.message : "bot 没接上"; div.classList.add("err"); }
    return;
  }
  if (!r.body || !r.body.getReader) {
    if (div) { div.textContent = "bot 没接上"; div.classList.add("err"); }
    return;
  }
  div.className = "msg bot md";
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let out = "", err = "", buf = "", last = 0, first = false;
  let secs = 0;
  const thinking = () => { div.innerHTML = '<span class="muted">正在思考… ' + secs + 's</span><span class="cur"></span>'; };
  thinking();
  const timer = setInterval(() => { if (!first) { secs++; thinking(); } }, 1000);
  const stopTimer = () => clearInterval(timer);
  const paint = (force) => {
    const now = Date.now();
    if (!force && now - last < 80) return;
    last = now;
    div.innerHTML = mdToHtml(out) + (err ? "" : '<span class="cur"></span>');
    const c = chatBox();
    if (c) c.scrollIntoView({ block: "nearest" });
  };
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const evt = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      for (const line of evt.split("\n")) {
        if (!line.startsWith("data:")) continue;
        const payload = line.slice(5).trim();
        if (!payload) continue;
        let obj;
        try { obj = JSON.parse(payload); } catch (e) { continue; }
        if (obj.t) { out += obj.t; first = true; stopTimer(); }
        if (obj.error) err = obj.error;
      }
      if (out) paint(false);
    }
  }
  stopTimer();
  if (err && !out) {
    div.textContent = err;
    div.classList.add("err");
  } else {
    paint(true);
    autoGo(out, div);
  }
}

export function renderChips() {
  const box = document.getElementById("chips");
  if (!box) return;
  const shown = COMMON_OPEN ? COMMON_ASKS : COMMON_ASKS.slice(0, 3);
  let html = shown.map((a) =>
    `<span class="chip on" data-action="ask:suggestion" data-q="${esc(a.q)}">${esc(a.t)}</span>`).join("");
  if (COMMON_ASKS.length > 3) {
    html += `<span class="chip" data-action="ask:more" style="flex:0 0 auto;color:var(--tx3)">${COMMON_OPEN ? "收起 ‹" : "更多 ›"}</span>`;
  }
  box.innerHTML = html;
}

export function addNextChips(kind, cards, player) {
  const box = chatBox();
  if (!box) return;
  let t = (cards && cards[0] && cards[0].title) || "";
  if (!t && player && player.items) t = player.items[0].title || "";
  let a = (player && player.items && player.items[0] && (player.items[0].sub || "").split("·").slice(-1)[0].trim()) || "周杰伦";
  const rows = (NEXT[kind] || ["我上次看到哪了", "听点周杰伦", "刚才改过什么"]).slice(0, 3)
    .map((s) => s.replace("{t}", t).replace("{a}", a)).filter((s) => s.length > 2 && !s.includes("{"));
  if (!rows.length) return;
  const row = document.createElement("div");
  row.className = "chips";
  row.style.margin = "2px 0 4px 0";
  for (const q of rows) {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.textContent = q;
    chip.setAttribute("data-action", "ask:suggestion");
    chip.setAttribute("data-q", q);
    row.appendChild(chip);
  }
  box.appendChild(row);
  box.scrollIntoView({ block: "nearest" });
}

export function mount() {
  renderChips();
  const ask = document.getElementById("ask");
  if (ask) {
    ask.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) doAsk(e.target.value);
    });
  }
}

export const actions = {
  "ask:send": () => doAsk(document.getElementById("ask")?.value || ""),
  "ask:clear": () => {
    const chat = chatBox();
    if (!chat) return;
    chat.innerHTML = "";
    chat.hidden = true;
    LAST_ASK = "";
  },
  "ask:suggestion": (el) => doAsk(el.dataset.q || ""),
  "ask:more": () => { COMMON_OPEN = !COMMON_OPEN; renderChips(); },
  "ask:confirm-ok": async (el) => {
    const row = el.closest(".confirm");
    if (!row) return;
    const token = row.dataset.token;
    row.remove();
    try {
      const d = await api("/api/ask/confirm", { method: "POST", body: { token } });
      addMsg(d.reply || d.error || "没结果", "bot", !d.ok);
    } catch (e) {
      addMsg(e && e.message ? e.message : "没结果", "bot", true);
    }
  },
  "ask:confirm-cancel": (el) => {
    const row = el.closest(".confirm");
    if (row) row.remove();
    addMsg("好，不改。", "bot");
  },
};
