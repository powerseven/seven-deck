/* 给 Calibre-Web 加「用 Foliate 阅读」入口（decisions/0069）。
 * 由前置 nginx 的 sub_filter 注入到每个 HTML 页面的 </body> 前。
 *
 * 关键：Calibre-Web 有两种打开书的方式——
 *   1) 独立详情页  /book/<id>
 *   2) 列表页上的「书籍详情」弹窗（内容异步填充，URL 还是 /page/N）
 * 所以不能按 URL 判断，而是**盯着 DOM 里出现的 /read/<id>/<fmt> 链接**，
 * 在旁边插一个同款按钮。MutationObserver 负责弹窗后填充出来的情况。
 * 不碰 Calibre 模板，升级不会丢。
 */
(function () {
  var LINK = 'a[href*="/read/"]'
  var RE = /^\/read\/(\d+)\/([A-Za-z0-9]+)/

  function inject() {
    var links = document.querySelectorAll(LINK)
    for (var i = 0; i < links.length; i++) {
      var a = links[i]
      var m = (a.getAttribute('href') || '').match(RE)
      if (!m) continue                       // 跳过 /read/stored 这类导航链接
      var id = m[1], fmt = m[2].toLowerCase()
      if (a.getAttribute('data-folio')) continue
      a.setAttribute('data-folio', '1')
      if (document.getElementById('folioBtn-' + id)) continue
      var btn = document.createElement('a')
      btn.id = 'folioBtn-' + id
      btn.className = 'btn btn-success'
      btn.href = '/folio/?id=' + encodeURIComponent(id) + '&fmt=' + fmt
      btn.style.marginLeft = '6px'
      btn.innerHTML = '<span class="glyphicon glyphicon-book"></span> 用 Foliate 阅读'
      if (a.parentNode) a.parentNode.insertBefore(btn, a.nextSibling)
    }
  }

  var timer = null
  function schedule() {
    if (timer) return
    timer = setTimeout(function () { timer = null; inject() }, 200)
  }

  if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', schedule)
  else schedule()

  try {
    new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true })
  } catch (e) { /* 老浏览器退化为定时重试 */ }

  setInterval(inject, 3000)
  document.addEventListener('click', function () { setTimeout(inject, 400) }, true)
})()
