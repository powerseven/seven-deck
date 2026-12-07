// 唯一入口：主题/日期/委托注册 → 一次 deck bootstrap → 首屏后次级加载。
import { api } from "./api.js";
import { toast, mountActions, actions as domActions } from "./dom.js";
import * as deck from "./deck.js";
import * as services from "./services.js";
import * as now from "./now.js";
import * as player from "./player.js";
import * as playerSession from "./player-session.js";
import * as ask from "./ask.js";
import * as autogo from "./autogo.js";
import * as admin from "./admin.js";
import * as pages from "./pages.js";
import * as bookmarks from "./bookmarks.js";
import * as bookshelf from "./bookshelf.js";

const PAPER = { light: "#f2f4f6", dark: "#0b0d11" };
let started = false;

function greet() {
  const h = new Date().getHours();
  const word = h < 6 ? "凌晨好" : h < 11 ? "早安" : h < 14 ? "午安" : h < 18 ? "下午好" : h < 23 ? "晚上好" : "夜深了";
  const el = document.getElementById("greet");
  if (el) el.textContent = word;
}

function paintIssue() {
  const d = new Date();
  const wd = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][d.getDay()];
  const el = document.getElementById("issue");
  if (el) el.textContent = `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${wd}`;
}

function paintThemeColor() {
  const m = document.querySelector('meta[name="theme-color"]');
  if (m) m.setAttribute("content", PAPER[document.documentElement.dataset.theme] || PAPER.light);
}

function toggleTheme() {
  const h = document.documentElement;
  h.dataset.theme = h.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("deck-theme", h.dataset.theme); } catch (e) {}
  paintThemeColor();
  toast(h.dataset.theme === "dark" ? "已切到深色" : "已切到浅色", { timeout: 1400 });
}

async function copyVersion() {
  const el = document.getElementById("ver");
  const t = (el && el.dataset.info) || "版本信息加载中…";
  try { await navigator.clipboard.writeText(t); } catch (e) {}
  toast(t, { timeout: 4200 });
}

async function loadVersion() {
  try {
    const d = await api("/api/version", { silent: true });
    if (!d || !d.hash) return;
    const el = document.getElementById("ver");
    if (!el) return;
    el.textContent = "v" + d.hash + " · " + d.built;
    el.dataset.info = "HTML v" + d.hash + "\n构建 " + d.built + "\n大小 " + d.size + " 字节\n容器已运行 " + d.uptime;
  } catch (e) {}
}

async function refreshAll() {
  const d = await deck.refresh();
  if (!d) return;
  now.apply(d.now || []);
  services.applyDeck(d.services || []);
  services.refreshHealth(d.services || []);
  admin.paintAdminEntry();
  toast("已重新抓取");
  services.scheduleSvcBlock();
  bookmarks.paintExtBlock();
  pages.paintPubBlock();
  services.paintFeed();
  bookshelf.load();
}

const actions = {
  ...domActions,
  ...services.actions,
  ...now.actions,
  ...player.actions,
  ...ask.actions,
  ...autogo.actions,
  ...admin.actions,
  ...pages.actions,
  ...bookmarks.actions,
  ...bookshelf.actions,
  "ui:toggle-theme": () => toggleTheme(),
  "deck:refresh": () => refreshAll(),
  "ui:copy-version": () => copyVersion(),
};

function scheduleAfterFirstPaint() {
  const run = () => {
    services.scheduleSvcBlock();
    bookmarks.paintExtBlock();
    services.paintFeed();
    pages.paintPubBlock();
    bookshelf.load();
    playerSession.loadResume();
    playerSession.loadHist();
    admin.loadNotifs();
    services.paintHealth([]);
    services.armHealthFallback();
    loadVersion();
  };
  if (window.requestIdleCallback) requestIdleCallback(run, { timeout: 1200 });
  else setTimeout(run, 60);
}

function purgeServiceWorkers() {
  if (!("serviceWorker" in navigator && navigator.serviceWorker.getRegistrations)) return;
  const KEY = "sw_purged_v3";
  navigator.serviceWorker.getRegistrations().then((rs) => {
    if (!rs.length) return;
    Promise.all(rs.map((r) => r.unregister().catch(() => {})))
      .then(() => ("caches" in window) ? caches.keys().then((ks) => Promise.all(ks.map((k) => caches.delete(k)))) : null)
      .then(() => {
        if (!sessionStorage.getItem(KEY)) {
          sessionStorage.setItem(KEY, "1");
          location.reload();
        }
      })
      .catch(() => {});
  }).catch(() => {});
}

export async function init() {
  if (started) return;
  started = true;
  try {
    const t = localStorage.getItem("deck-theme");
    if (t === "dark" || t === "light") document.documentElement.dataset.theme = t;
  } catch (e) {}
  paintThemeColor();
  paintIssue();
  greet();
  mountActions(actions);
  playerSession.mount();
  playerSession.setOnSaved(() => now.refresh({ force: true, silent: true }).catch(() => {}));
  player.mount();
  ask.mount();
  admin.mount();
  services.mount();
  now.mount();
  purgeServiceWorkers();

  const d = await deck.bootstrap(); // 首屏唯一一次 deck 请求
  if (!d) return;
  now.apply(d.now || []);
  services.applyDeck(d.services || []);
  admin.paintAdminEntry();
  scheduleAfterFirstPaint();
}

if (typeof document !== "undefined") init();
