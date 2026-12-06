/* 七小站统一返回入口 · 注入到 reader / ting / pod 的每个 HTML 页面。
 *
 * 这三个界面挂在各自应用的域名/子路径下，用户从 deck 点进去后没有站内
 * 返回入口。这里用 nginx sub_filter 在 </body> 前加一条同源脚本，
 * 由脚本插入固定定位的「← 回七小站」链接（decisions/0088/0089）。
 *
 * - 不依赖目标应用的 CSS/框架，纯 DOM + 内联样式；
 * - 幂等：重复注入或 SPA 重渲染不会出现两条；
 * - 目标不写死单一域名：优先 `window.SEVEN_DECK_HOME`（部署可注入），
 *   否则从当前主机把首段换成 `deck.`（book.example.com →
 *   deck.example.com，保留端口）；推导不出时退回 `/`。
 *   不能默认写 `/`：在 book/audiobook 域上 `/` 会落到 Calibre-Web / ABS 自己。
 */
(function () {
  var ID = 'sevenDeckBack';
  function deckHome() {
    try {
      var forced = window.SEVEN_DECK_HOME;
      if (forced) return String(forced).replace(/\/+$/, '') + '/';
      var host = location.hostname || '';
      var parts = host.split('.');
      // 只处理正常域名；IP/单段主机推导不出 deck 域，交给部署注入。
      if (parts.length >= 3 && !/^\d+$/.test(parts[0])) {
        var port = location.port ? ':' + location.port : '';
        return location.protocol + '//deck.' + parts.slice(1).join('.') + port + '/';
      }
    } catch (e) { /* 取不到 location 就退回下面的相对入口 */ }
    return '/';
  }
  function mount() {
    if (document.getElementById(ID)) return;
    if (!document.body) return;
    var a = document.createElement('a');
    a.id = ID;
    a.href = deckHome();
    a.textContent = '← 回七小站';
    a.setAttribute('aria-label', '返回七小站首页');
    a.style.cssText = [
      'position:fixed',
      'left:14px',
      'bottom:14px',
      'z-index:2147483000',
      'padding:8px 12px',
      'border-radius:999px',
      'background:rgba(17,24,39,.88)',
      'color:#fff',
      'font:600 13px/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif',
      'text-decoration:none',
      'box-shadow:0 6px 20px rgba(0,0,0,.28)',
      'opacity:.92',
      'pointer-events:auto',
    ].join(';');
    a.addEventListener('mouseenter', function () { a.style.opacity = '1'; });
    a.addEventListener('mouseleave', function () { a.style.opacity = '.92'; });
    document.body.appendChild(a);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount);
  } else {
    mount();
  }
  // SPA 换页后 body 可能被整体替换，兜底再挂一次。
  try {
    new MutationObserver(mount).observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) { /* 老浏览器退化为一次挂载 */ }
})();
