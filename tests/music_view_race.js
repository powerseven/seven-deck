/**
 * 音乐页内联脚本的异步视图行为测试（decisions/0079 / D2 / N1）。
 *
 * 不引入浏览器：用最小 DOM stub 跑 web/music.html 里的真实 <script>，
 * 1) 控制 fetch 的返回顺序，验证「先发 A、再发 B、A 后返回」时最终视图仍是 B；
 * 2) 验证「艺人 → 艺人专辑 → 导航回全部专辑」后年份筛选控件重新可见。
 *
 * 用法：node tests/music_view_race.js web/music.html
 */
"use strict";

const fs = require("fs");
const vm = require("vm");

const pagePath = process.argv[2];
if (!pagePath) {
  console.error("usage: node tests/music_view_race.js <music.html>");
  process.exit(2);
}

const html = fs.readFileSync(pagePath, "utf8");
const match = html.match(/<script>([\s\S]*)<\/script>/);
if (!match) {
  console.error("music.html 里没有内联 <script>");
  process.exit(2);
}
const inlineScript = match[1];

const elements = new Map();
function makeElement(id) {
  return {
    id,
    hidden: false,
    textContent: "",
    innerHTML: "",
    value: "all",
    disabled: false,
    options: [],
    style: {},
    dataset: {},
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    addEventListener() {},
    removeEventListener() {},
    appendChild() {},
    focus() {},
    blur() {},
    getBoundingClientRect() { return { left: 0, width: 0 }; },
  };
}
function element(id) {
  if (!elements.has(id)) elements.set(id, makeElement(id));
  return elements.get(id);
}

class FakeAudio {
  constructor() {
    this.paused = true;
    this.duration = 0;
    this.currentTime = 0;
    this.volume = 1;
    this.preload = "";
  }
  addEventListener() {}
  load() {}
  play() { return Promise.resolve(); }
  pause() {}
}

function response(payload, status = 200) {
  return { status, json: async () => payload };
}

function defaultPayload(url) {
  if (url.indexOf("/api/music/context") >= 0) {
    return { ok: true, bound: true, emby: { name: "Tester" } };
  }
  if (url.indexOf("/api/music/years") >= 0) {
    return {
      ok: true,
      years: [],
      unknown: { tracks: 0, albums: 0 },
      total: { tracks: 0, albums: 0 },
    };
  }
  return { ok: true, items: [] };
}

let holdMode = false;
let failNextMatch = null;
const requests = [];
const pending = [];
function fakeFetch(url) {
  requests.push(url);
  if (failNextMatch && url.indexOf(failNextMatch) >= 0) {
    failNextMatch = null;
    return Promise.reject(new Error("network down"));
  }
  if (!holdMode) {
    return Promise.resolve(response(defaultPayload(url)));
  }
  return new Promise((resolve) => {
    pending.push({
      url,
      respond(payload) { resolve(response(payload)); },
    });
  });
}

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  fetch: fakeFetch,
  localStorage: { getItem: () => null, setItem() {} },
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  location: { href: "", reload() {} },
  document: {
    getElementById: element,
    querySelector: () => element("__query__"),
    querySelectorAll: () => [],
    addEventListener() {},
    documentElement: { dataset: {} },
  },
  Audio: FakeAudio,
};
sandbox.globalThis = sandbox;

vm.createContext(sandbox);
vm.runInContext(
  inlineScript + "\n;globalThis.__page = { state, go, show, openArtist, loadTracks, loadAlbums, onYearChange, epoch: () => viewEpoch };",
  sandbox,
  { filename: "music-inline.js" }
);

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function check(condition, label, extra) {
  if (!condition) {
    console.error("FAIL: " + label + (extra === undefined ? "" : " -> " + JSON.stringify(extra)));
    process.exitCode = 1;
  }
}

(async () => {
  // boot 里的若干请求先放行，等它们落地后再进入“扣住响应”的模式。
  await sleep(30);
  check(pending.length === 0, "boot 请求不应被扣住", pending.length);
  holdMode = true;

  const page = sandbox.__page;
  page.go("tracks"); // A：曲目请求先发
  page.go("albums"); // B：专辑请求后发
  await sleep(0);

  check(pending.length === 2, "应分别扣住曲目/专辑各一个请求", pending.map((p) => p.url));
  const tracksRequest = pending.find((p) => p.url.indexOf("/api/music/tracks") >= 0);
  const albumsRequest = pending.find((p) => p.url.indexOf("/api/music/albums") >= 0);
  check(!!tracksRequest, "缺少曲目请求");
  check(!!albumsRequest, "缺少专辑请求");

  // B 先返回并渲染，A 后返回；A 属于过期视图，必须被丢弃。
  albumsRequest.respond({
    ok: true,
    year: "all",
    total: 1,
    items: [{ ref: "B-album", title: "B 专辑", sub: "", year: 2009, image: "", count: 1 }],
  });
  await sleep(0);
  tracksRequest.respond({
    ok: true,
    year: "all",
    total: 1,
    items: [{ ref: "A-track", title: "A 曲目", artist: "A", album: "", year: 2009, dur: 1, image: "" }],
  });
  await sleep(10);

  check(page.state.view === "albums", "最终视图必须是后发的专辑（B）", page.state.view);
  check(element("view-albums").hidden === false, "专辑视图应可见");
  check(element("view-tracks").hidden === true, "曲目视图应被隐藏");
  check(
    page.state.albums.length === 1 && page.state.albums[0].ref === "B-album",
    "专辑列表应渲染 B 的数据",
    page.state.albums
  );
  check(page.state.tracks.length === 0, "过期的曲目响应不得写入 state", page.state.tracks.length);
  check(element("trackList").innerHTML === "", "过期的曲目响应不得更新 DOM");
  check(
    element("albumGrid").innerHTML.indexOf("B 专辑") >= 0,
    "最终 DOM 必须渲染专辑 B",
    element("albumGrid").innerHTML
  );
  check(
    element("albumGrid").innerHTML.indexOf("A 曲目") < 0,
    "过期响应 A 不得出现在最终 DOM",
    element("albumGrid").innerHTML
  );

  // N1：艺人 → 某艺人专辑 → 点导航「专辑」，年份筛选控件必须重新出现。
  holdMode = false;
  page.go("artists");
  await sleep(10);
  check(page.state.view === "artists", "应先进入艺人视图", page.state.view);
  await page.openArtist("artist-1", "测试艺人");
  await sleep(10);
  check(page.state.view === "albums", "打开艺人专辑后应进入专辑视图", page.state.view);
  check(page.state.albumScope === "artist", "艺人专辑 scope 应为 artist", page.state.albumScope);
  check(element("yearBar").hidden === true, "艺人专辑视图不应显示年份控件");
  page.go("albums");
  await sleep(10);
  check(page.state.view === "albums", "导航后应回到全部专辑", page.state.view);
  check(page.state.albumScope === "library", "导航后 scope 应恢复 library", page.state.albumScope);
  check(element("yearBar").hidden === false, "艺人 → 全部专辑后年份控件必须可见", element("yearBar").hidden);
  check(element("view-albums").hidden === false, "全部专辑视图应可见");
  check(element("view-artists").hidden === true, "艺人视图应隐藏");

  // A5 前端接线：选 2009 / 未标注 / 清空（all），请求必须带对应年份。
  requests.length = 0;
  page.go("tracks");
  await sleep(10);
  for (const [value, expected] of [["2009", "year=2009"], ["unknown", "year=unknown"], ["all", "year=all"]]) {
    requests.length = 0;
    page.onYearChange(value);
    await sleep(10);
    const last = requests.filter((u) => u.indexOf("/api/music/tracks") >= 0).pop();
    check(!!last && last.indexOf(expected) >= 0, `选 ${value} 后曲目请求必须带 ${expected}`, last);
  }

  // N2：加载更多失败后「加载更多」必须恢复，允许原地重试（不能永久隐藏）。
  page.go("tracks");
  await sleep(10);
  page.state.trackStart = 100;
  page.state.trackHasMore = true;
  page.state.tracks = [{ ref: "T", title: "已加载", artist: "", album: "", year: 2009, dur: 1, image: "" }];
  element("trackMoreBtn").hidden = false;
  failNextMatch = "/api/music/tracks";
  await page.loadTracks(false);
  await sleep(10);
  check(element("trackMoreBtn").hidden === false, "曲目加载更多失败后按钮必须可见", element("trackMoreBtn").hidden);
  check(
    element("tracksCount").textContent.indexOf("加载更多失败") >= 0,
    "曲目加载更多失败应提示可重试",
    element("tracksCount").textContent
  );
  await page.loadTracks(false); // 原地重试成功
  await sleep(10);
  check(element("trackMoreBtn").hidden === true, "曲目重试成功后按钮应按 hasMore 隐藏");

  page.go("albums");
  await sleep(10);
  page.state.hasMore = true;
  page.state.albums = [{ ref: "A", title: "已加载", sub: "", year: 2009, image: "", count: 1 }];
  element("moreBtn").hidden = false;
  failNextMatch = "/api/music/albums";
  await page.loadAlbums(false);
  await sleep(10);
  check(element("moreBtn").hidden === false, "专辑加载更多失败后按钮必须可见", element("moreBtn").hidden);
  check(
    element("albumsCount").textContent.indexOf("加载更多失败") >= 0,
    "专辑加载更多失败应提示可重试",
    element("albumsCount").textContent
  );
  await page.loadAlbums(false); // 原地重试成功
  await sleep(10);
  check(element("moreBtn").hidden === true, "专辑重试成功后按钮应按 hasMore 隐藏");

  if (process.exitCode) process.exit(process.exitCode);
  console.log("ok: stale view response dropped, final render = albums (B)");
  console.log("ok: year bar visible after artist -> albums navigation");
  console.log("ok: year change requests carry selected year");
  console.log("ok: load-more failure keeps retry button");
})();
