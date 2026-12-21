"""Minimal, safe Markdown -> HTML for assistant answers (no external package).

Text is HTML-escaped first, so nothing the model writes can inject markup;
only headings, bold/italic, inline code, lists, tables and internal links
(/odoo/...) are rendered.
"""
import html
import re

_LINK = re.compile(r'\[([^\]]+)\]\((/odoo/[^)\s]*|/web#[^)\s]*)\)')
_BOLD = re.compile(r'\*\*(.+?)\*\*')
_ITALIC = re.compile(r'(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])')
_CODE = re.compile(r'`([^`]+)`')


def _inline(text):
    text = html.escape(text, quote=False)
    text = _CODE.sub(r'<code>\1</code>', text)
    text = _BOLD.sub(r'<strong>\1</strong>', text)
    text = _ITALIC.sub(r'<em>\1</em>', text)
    return _LINK.sub(lambda m: '<a href="%s" target="_blank">%s</a>' % (html.escape(m.group(2)), m.group(1)), text)


def _is_table_sep(line):
    return bool(re.match(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$', line))


def _cells(line):
    line = line.strip()
    if line.startswith('|'):
        line = line[1:]
    if line.endswith('|'):
        line = line[:-1]
    return [c.strip() for c in line.split('|')]


def to_html(text):
    if not text:
        return ''
    lines = text.replace('\r\n', '\n').split('\n')
    out, i, n = [], 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        # table
        if '|' in stripped and i + 1 < n and _is_table_sep(lines[i + 1]):
            head = _cells(stripped)
            rows = []
            i += 2
            while i < n and '|' in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            out.append('<div class="table-responsive"><table class="table table-sm table-bordered o_aisp_md_table">')
            out.append('<thead><tr>%s</tr></thead>' % ''.join('<th>%s</th>' % _inline(c) for c in head))
            out.append('<tbody>%s</tbody></table></div>' % ''.join(
                '<tr>%s</tr>' % ''.join('<td>%s</td>' % _inline(c) for c in r) for r in rows))
            continue
        # heading
        m = re.match(r'^(#{1,4})\s+(.*)$', stripped)
        if m:
            level = min(len(m.group(1)) + 3, 6)
            out.append('<h%d>%s</h%d>' % (level, _inline(m.group(2)), level))
            i += 1
            continue
        # lists
        if re.match(r'^([-*•]|\d+[.)])\s+', stripped):
            ordered = bool(re.match(r'^\d+[.)]\s+', stripped))
            tag = 'ol' if ordered else 'ul'
            items = []
            while i < n and re.match(r'^\s*([-*•]|\d+[.)])\s+', lines[i]):
                items.append(re.sub(r'^\s*([-*•]|\d+[.)])\s+', '', lines[i]))
                i += 1
            out.append('<%s>%s</%s>' % (tag, ''.join('<li>%s</li>' % _inline(x) for x in items), tag))
            continue
        if re.match(r'^-{3,}$', stripped):
            out.append('<hr/>')
            i += 1
            continue
        # paragraph
        para = [stripped]
        i += 1
        while i < n and lines[i].strip() and not re.match(r'^(#{1,4}\s|([-*•]|\d+[.)])\s|-{3,}$)', lines[i].strip()) \
                and not ('|' in lines[i] and i + 1 < n and _is_table_sep(lines[i + 1])):
            para.append(lines[i].strip())
            i += 1
        out.append('<p>%s</p>' % '<br/>'.join(_inline(p) for p in para))
    return ''.join(out)
