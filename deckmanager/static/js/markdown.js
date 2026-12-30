/* Turns a model's Markdown reply into HTML for the Deck Lab. Covers what chat
   replies use, and stays readable when a reply is only half written. All text is
   escaped before any tags are added, so a reply can't inject markup of its own. */

const markdown = (() => {
  const FENCE = /^\s*(`{3,}|~{3,})\s*([^`]*)$/;
  const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
  const QUOTE = /^ {0,3}>\s?/;
  const ITEM = /^(\s*)([-*+]|\d{1,4}[.)])\s+(.*)$/;
  const TABLE_RULE = /^[\s|:-]*-[\s|:-]*$/;

  const escape = (s) => s.replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const indent = (line) => line.length - line.trimStart().length;
  const isTable = (lines, i) => lines[i].includes('|') && i + 1 < lines.length
    && lines[i + 1].includes('|') && TABLE_RULE.test(lines[i + 1]);
  const startsBlock = (line) => FENCE.test(line) || HEADING.test(line)
    || RULE.test(line) || QUOTE.test(line) || ITEM.test(line);

  function inline(text) {
    // Finished pieces are set aside so emphasis can't match inside them.
    const kept = [];
    const keep = (html) => `\uE000${kept.push(html) - 1}\uE001`;
    const open = (url) => keep(`<a href="${url}" target="_blank" rel="noopener noreferrer">`);

    return escape(text.replace(/[\uE000\uE001]/g, ''))
      .replace(/(`+)(.+?)\1(?!`)/g, (_, ticks, code) => keep(`<code>${code.trim()}</code>`))
      .replace(/\\([\\`*_{}[\]()#+\-.!|~>])/g, (_, c) => keep(c))
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => `${open(url)}${label}${keep('</a>')}`)
      .replace(/(^|[\s(])(https?:\/\/[^\s<]*[^\s<.,;:!?)])/g, (_, pre, url) =>
        `${pre}${open(url)}${keep(url)}${keep('</a>')}`)
      .replace(/\*\*(?=\S)(.+?\*?)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^\w])__(?=\S)(.+?)__(?!\w)/g, '$1<strong>$2</strong>')
      // Not after a slash or before one: */* is a creature's size, not emphasis.
      .replace(/(^|[^\w*/])\*(?=[^\s*/])([^*]*[^\s*])\*(?![\w*])/g, '$1<em>$2</em>')
      .replace(/(^|[^\w])_(?=[^\s_])([^_]*[^\s_])_(?!\w)/g, '$1<em>$2</em>')
      .replace(/~~(?=\S)(.+?)~~/g, '<del>$1</del>')
      .replace(/\n/g, '<br>')
      .replace(/\uE000(\d+)\uE001/g, (_, i) => kept[i]);
  }

  function codeBlock(lang, body) {
    if (lang.trim().toLowerCase() !== 'swaps') {
      return `<pre><code>${escape(body.join('\n'))}</code></pre>`;
    }
    return `<pre class="swaps"><code>${body.map((line) => {
      const kind = /^\s*\+/.test(line) ? 'in' : /^\s*[-–]/.test(line) ? 'out' : '';
      return `<span class="${kind}">${escape(line)}</span>`;
    }).join('\n')}</code></pre>`;
  }

  function cells(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '')
      .split(/(?<!\\)\|/).map((c) => inline(c.trim()));
  }

  function blocks(lines) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      let m;

      if (!line.trim()) {
        i++;
      } else if ((m = FENCE.exec(line))) {
        const [, mark, lang] = m;
        const body = [];
        for (i++; i < lines.length; i++) {
          const end = lines[i].trim();
          if (end.length >= mark.length && end === mark[0].repeat(end.length)) break;
          body.push(lines[i]);
        }
        i++;
        out.push(codeBlock(lang, body));
      } else if ((m = HEADING.exec(line))) {
        out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`);
        i++;
      } else if (RULE.test(line)) {
        out.push('<hr>');
        i++;
      } else if (QUOTE.test(line)) {
        const body = [];
        while (i < lines.length && QUOTE.test(lines[i])) body.push(lines[i++].replace(QUOTE, ''));
        out.push(`<blockquote>${blocks(body)}</blockquote>`);
      } else if (isTable(lines, i)) {
        const head = cells(line);
        const rows = [];
        for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]));
        out.push(`<div class="table"><table><thead><tr>${head.map((c) => `<th>${c}</th>`).join('')}</tr></thead>
          <tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
      } else if ((m = ITEM.exec(line))) {
        const base = m[1].length;
        const ordered = /\d/.test(m[2]);
        const items = [];
        while (i < lines.length) {
          const item = ITEM.exec(lines[i]);
          if (!item || item[1].length > base || /\d/.test(item[2]) !== ordered || RULE.test(lines[i])) break;
          const width = lines[i].length - item[3].length;
          const body = [item[3]];
          for (i++; i < lines.length; i++) {
            const next = lines[i];
            // Anything indented past the bullet belongs to it. So does plain
            // text straight after it, but not once there's been a blank line.
            if (next.trim() && indent(next) <= base
                && (startsBlock(next) || !lines[i - 1].trim())) break;
            body.push(next.slice(Math.min(indent(next), width)));
          }
          items.push(`<li>${blocks(body)}</li>`);
        }
        out.push(ordered
          ? `<ol start="${parseInt(m[2], 10)}">${items.join('')}</ol>`
          : `<ul>${items.join('')}</ul>`);
      } else {
        const body = [line.trim()];
        for (i++; i < lines.length && lines[i].trim() && !startsBlock(lines[i])
          && !isTable(lines, i); i++) body.push(lines[i].trim());
        out.push(`<p>${inline(body.join('\n'))}</p>`);
      }
    }
    return out.join('\n');
  }

  return (text) => blocks(String(text ?? '').replace(/\r\n?/g, '\n').replace(/\t/g, '    ').split('\n'));
})();
