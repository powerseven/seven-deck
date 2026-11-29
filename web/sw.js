// 七小站 service worker —— 自毁版（2026-11-05）
// 目的：把历史上注册过的一切旧 SW 干净卸载，并清空所有 cache。
// 这个站点完全不需要 SW（HTML 和 API 都走网络），旧 SW 反而让用户卡在旧页面。
// 部署后浏览器拉到这份新文件 → 立即自我注销 → 用户从此永远拿最新页面。

self.addEventListener('install', (e) => {
  self.skipWaiting();
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    try {
      const keys = await caches.keys();
      await Promise.all(keys.map(k => caches.delete(k)));
    } catch (err) {}
    try {
      await self.registration.unregister();
    } catch (err) {}
    try {
      const cs = await self.clients.matchAll({ type: 'window' });
      cs.forEach(c => { try { c.navigate(c.url); } catch (err) {} });
    } catch (err) {}
  })());
});

// 不再拦截任何请求：全部交给浏览器走网络
self.addEventListener('fetch', () => {});
