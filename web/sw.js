// Seven's Deck service worker（decisions/0025）
// 只干一件事：给图标和 manifest 兜底，让「加到主屏」成为真 PWA。
// **页面和 API 永远走网络**——HTML 不缓存是本仓库的硬规则（no-cache 中间件），
// SW 不许把它破了：这里绝不动 /、/api/*、/login。
// 版本号要动才有效果：manifest 里的 theme_color / background_color 换了缺省主题
//（浅色），旧缓存会把深色那份 manifest 一直喂给已安装的主屏入口。
const CACHE = 'deck-static-v2';
const ASSETS = [
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/icons/apple-touch-icon.png'
];

self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // 只接管静态资产；页面 / API 一概 return，交给浏览器默认行为（走网络）
  if (!url.pathname.startsWith('/icons/') && url.pathname !== '/manifest.webmanifest') return;
  e.respondWith(
    caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res.ok) c.put(req, res.clone());
      return res;
    })
  );
});
