// decisions/0022 的 Markdown 子集渲染器：先 mdEsc 再拼标签，链接白名单不变。

export function mdEsc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
export function mdHref(u){
  u = String(u || '').trim();
  return /^(https?:\/\/|mailto:|\/)/i.test(u) ? u : '#';
}
export function mdInline(s){
  const keep = [];
  const hold = (html) => { keep.push(html); return '\u0001' + (keep.length - 1) + '\u0001'; };
  s = s.replace(/`([^`\n]+)`/g, (m, c) => hold('<code>' + c + '</code>'));
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g,
    (m, alt, u) => hold('<img src="' + mdHref(u) + '" alt="' + alt + '" loading="lazy">'));
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,
    (m, t, u) => hold('<a href="' + mdHref(u) + '" target="_blank" rel="noopener">' + t + '</a>'));
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
  s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  // 裸链接（模型常直接贴 https://…）；前面可能是空格、括号或中英文冒号
  s = s.replace(/(^|[\s(（:：])(https?:\/\/[^\s<）)」]+)/g,
    (m, pre, u) => pre + hold('<a href="' + u + '" target="_blank" rel="noopener">' + u + '</a>'));
  return s.replace(/\u0001(\d+)\u0001/g, (m, i) => keep[+i] || '');
}
export function mdToHtml(src){
  const lines = String(src || '').replace(/\r\n?/g,'\n').split('\n');
  const out = [];
  const sep = (l) => /^\s*\|?[\s:|-]+\|?\s*$/.test(l) && l.includes('|') && l.includes('-');
  const cells = (l) => l.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(x => x.trim());
  let i = 0;
  while (i < lines.length){
    const line = lines[i];
    if (/^\s*$/.test(line)){ i++; continue; }
    if (/^\s*```/.test(line)){                       // 围栏代码块
      const buf = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])){ buf.push(lines[i]); i++; }
      i++;
      out.push('<pre><code>' + mdEsc(buf.join('\n')) + '</code></pre>');
      continue;
    }
    const h = line.match(/^\s*(#{1,6})\s+(.*)$/);     // 标题（压到 h3–h6，别抢页面层级）
    if (h){
      const lv = Math.min(h[1].length + 2, 6);
      out.push('<h' + lv + '>' + mdInline(mdEsc(h[2])) + '</h' + lv + '>');
      i++; continue;
    }
    if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)){ out.push('<hr>'); i++; continue; }
    if (line.includes('|') && i + 1 < lines.length && sep(lines[i+1])){  // 表格
      const head = cells(line); i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()){ rows.push(cells(lines[i])); i++; }
      let html = '<table><thead><tr>' + head.map(c => '<th>' + mdInline(mdEsc(c)) + '</th>').join('') + '</tr></thead><tbody>';
      for (const r of rows) html += '<tr>' + r.map(c => '<td>' + mdInline(mdEsc(c)) + '</td>').join('') + '</tr>';
      out.push(html + '</tbody></table>');
      continue;
    }
    if (/^\s*>\s?/.test(line)){                       // 引用
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])){ buf.push(lines[i].replace(/^\s*>\s?/,'')); i++; }
      out.push('<blockquote>' + buf.map(b => mdInline(mdEsc(b))).join('<br>') + '</blockquote>');
      continue;
    }
    if (/^\s*(?:[-*+]|\d+[.)])\s+/.test(line)){       // 列表（有序/无序分开收，不混装）
      const ordered = /^\s*\d+[.)]\s+/.test(line);
      const sameType = ordered ? /^\s*\d+[.)]\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/;
      const items = [];
      while (i < lines.length){
        const m = lines[i].match(sameType);
        if (!m) break;
        items.push(mdInline(mdEsc(m[1]))); i++;
      }
      const tag = ordered ? 'ol' : 'ul';
      out.push('<' + tag + '>' + items.map(x => '<li>' + x + '</li>').join('') + '</' + tag + '>');
      continue;
    }
    const buf = [];                                   // 段落（行内软换行保留）
    while (i < lines.length && !/^\s*$/.test(lines[i])
           && !/^\s*```/.test(lines[i]) && !/^\s*#{1,6}\s+/.test(lines[i])
           && !/^\s*(?:[-*+]|\d+[.)])\s+/.test(lines[i]) && !/^\s*>/.test(lines[i])
           && !/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i])){ buf.push(lines[i]); i++; }
    out.push('<p>' + buf.map(b => mdInline(mdEsc(b))).join('<br>') + '</p>');
  }
  return out.join('\n');
}

/* ── 我的页面（decisions/0048）：AI 生成的 HTML 挂 /pub/<slug>/ ── */
