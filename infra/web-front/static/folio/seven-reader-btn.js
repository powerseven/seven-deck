/* 七小书阅读器入口 · 注入到 Calibre-Web 的每个页面（nginx sub_filter）。
 *
 * 覆盖 Calibre-Web 的两种书籍详情渲染（decisions/0069 踩过的坑）：
 *   1) 独立页  /book/<id>            —— 页面上有 <a id="readbtn" href="/read/<id>/<fmt>">
 *   2) 列表页的「书籍详情」弹窗      —— 内容 AJAX 填充，URL 仍是 /page/N
 * 所以不能按 URL 判断，只能盯着 DOM 里出现的 /read/<id>/<fmt> 链接，
 * 在旁边插一个同款按钮；MutationObserver 负责弹窗后出现的情况。
 *
 * 2026-11-01：加 MutationObserver + 点击补一次 + 3s 轮询，
 * 并支持「同书多格式」——优先 epub，只有 PDF 时按钮带小字说明。
 */
(function () {
  var READER = '/reader';                     // 同源（book 域 /reader/ 反代到 seven-reader）
  var LINK = 'a[href*="/read/"]';
  var RE = /^\/read\/(\d+)\/([A-Za-z0-9]+)/;
  var RANK = { epub: 0, azw3: 1, mobi: 2, pdf: 8 };   // 越小越优先

  function rank(f) { return f in RANK ? RANK[f] : 5; }

  function inject() {
    var links = document.querySelectorAll(LINK);
    var best = {};                            // book_id -> {a, fmt}
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      var m = (a.getAttribute('href') || '').match(RE);
      if (!m) continue;                       // 跳过 /read/stored 这类导航链接
      var id = m[1], fmt = m[2].toLowerCase();
      if (!best[id] || rank(fmt) < rank(best[id].fmt)) best[id] = { a: a, fmt: fmt };
    }
    for (var bid in best) {
      if (document.getElementById('sevenReaderBtn-' + bid)) continue;
      var b = best[bid];
      if (!b.a || !b.a.parentNode) continue;
      var isPdf = b.fmt === 'pdf';
      var btn = document.createElement('a');
      btn.id = 'sevenReaderBtn-' + bid;
      btn.href = READER + '/read/' + encodeURIComponent(bid);
      btn.className = 'btn btn-success';
      btn.style.marginLeft = '6px';
      btn.textContent = isPdf ? '用七小书阅读' : '用七小书阅读（可标注）';
      btn.title = isPdf
        ? '七小书阅读器：这本只有 PDF，能阅读但暂不支持划线批注'
        : '七小书阅读器：划词高亮 / 批注 / 进度云端同步 / 多用户独立';
      if (isPdf) {
        var tip = document.createElement('span');
        tip.style.cssText = 'opacity:.72;font-size:11px;margin-left:4px';
        tip.textContent = 'PDF 只能阅读、不支持标注';
        btn.appendChild(tip);
      }
      b.a.parentNode.insertBefore(btn, b.a.nextSibling);
    }
  }

  var timer = null;
  function schedule() {
    if (timer) return;
    timer = setTimeout(function () { timer = null; inject(); }, 150);
  }

  if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', schedule);
  else schedule();

  try {
    new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) { /* 老浏览器退化为轮询 */ }

  setInterval(inject, 3000);                     // 兜底
  document.addEventListener('click', function () { setTimeout(inject, 300) }, true);
})();
