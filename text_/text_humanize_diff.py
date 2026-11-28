"""
Страница «было / стало» для переписанного отчёта: слева оригинал, справа правка, слова подсвечены.

Показывает, что именно сделал `text_humanize` с HTML-отчётом: только изменённые
абзацы, пункты и ячейки, по разделам исходника, с пословной подсветкой
(красным — ушло, зелёным — пришло). Страница самодостаточна: один файл, тёмная
тема, на телефоне колонки встают друг под друга.

CLI:

    python -m text_.text_humanize_diff report.html report.human.html --out diff.html
"""
import argparse
import difflib
import html
import re
import sys

from text_.text_humanize import text_humanize_leaves

TEXT_HUMANIZE_DIFF_CSS = """
:root{--bg:#fafaf7;--fg:#1d1d1b;--mut:#6b6b66;--card:#fff;--line:#e3e2dc;--del:#fbd9d4;--deltx:#8a1f11;--ins:#d4f0d9;--instx:#14602a}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#15161a;--fg:#e8e8e4;--mut:#9a9a94;--card:#1d1f25;--line:#2f323a;--del:#4a2320;--deltx:#ffb4a8;--ins:#1c3d26;--instx:#9be3ae}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:1.5rem;margin:0 0 4px}h2{font-size:1.15rem;margin:32px 0 10px;padding-top:8px;border-top:1px solid var(--line)}
.sub{color:var(--mut);margin:0 0 20px}.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:0 0 12px}
.cell{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;overflow-wrap:anywhere}
.cell small{display:block;color:var(--mut);font-size:.75rem;text-transform:uppercase;letter-spacing:.04em;margin-bottom:4px}
del{background:var(--del);color:var(--deltx);text-decoration:none;border-radius:3px;padding:0 1px}
ins{background:var(--ins);color:var(--instx);text-decoration:none;border-radius:3px;padding:0 1px}
@media (max-width:720px){.row{grid-template-columns:1fr}}
"""


def text_humanize_diff_html(src_html: str, new_html: str, title: str = '') -> dict:
    """Собрать страницу «слева оригинал, справа правка»; вернуть {'html', 'changed', 'total'}.

    ⚠ Разметка у обоих текстов обязана совпадать (так выдаёт `text_humanize`):
    элементы сопоставляются по номеру, не по тексту. Не совпало число — ValueError.
    """
    a_spans, b_spans = text_humanize_leaves(src_html), text_humanize_leaves(new_html)
    if len(a_spans) != len(b_spans):
        raise ValueError(f'разметка разошлась: элементов {len(a_spans)} против {len(b_spans)}')
    title = title or _title(src_html)
    rows, section, changed = [], '', 0
    for (a0, a1), (b0, b1) in zip(a_spans, b_spans):
        left, right = _plain(src_html[a0:a1]), _plain(new_html[b0:b1])
        if re.match(r'h[1-3]\b', src_html[src_html.rfind('<', 0, a0) + 1:a0]):
            section = left
            rows.append(f'<h2>{html.escape(left)}</h2>')
            continue
        if left == right:
            continue
        changed += 1
        l_html, r_html = _words(left, right)
        rows.append('<div class="row"><div class="cell"><small>было</small>' + l_html
                    + '</div><div class="cell"><small>стало</small>' + r_html + '</div></div>')
    body = _drop_empty_sections(rows)
    page = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}: было и стало</title><style>{TEXT_HUMANIZE_DIFF_CSS}</style></head>'
            f'<body><main><h1>{html.escape(title)}: было и стало</h1>'
            f'<p class="sub">Изменено {changed} из {len(a_spans)} текстовых блоков. '
            f'Слева оригинал, справа правка; <del>красным</del> — что ушло, <ins>зелёным</ins> — что пришло. '
            f'Без изменений блоки не показаны.</p>{body}</main></body></html>')
    return {'html': page, 'changed': changed, 'total': len(a_spans)}


# ── приватное ──


def _plain(fragment: str) -> str:
    text = html.unescape(re.sub(r'<[^>]+>', '', re.sub(r'</(?:span|b|i|a)>', ' \\g<0>', fragment)))
    return re.sub(r'\s+([.,;:!?)»])', r'\1', re.sub(r'\s+', ' ', text)).strip()


def _title(src_html: str) -> str:
    m = re.search(r'<title>(.*?)</title>', src_html, re.S | re.I)
    return _plain(m.group(1)) if m else 'Отчёт'


def _words(left: str, right: str):
    a, b = re.findall(r'\S+|\s+', left), re.findall(r'\S+|\s+', right)
    l_out, r_out = [], []
    for op, i0, i1, j0, j1 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        l_txt, r_txt = html.escape(''.join(a[i0:i1])), html.escape(''.join(b[j0:j1]))
        if op == 'equal':
            l_out.append(l_txt)
            r_out.append(r_txt)
            continue
        if l_txt.strip():
            l_out.append(f'<del>{l_txt}</del>')
        if r_txt.strip():
            r_out.append(f'<ins>{r_txt}</ins>')
    return ''.join(l_out), ''.join(r_out)


def _drop_empty_sections(rows: list) -> str:
    """Заголовок без единой правки под ним не показывается."""
    out = []
    for i, row in enumerate(rows):
        if row.startswith('<h2>') and (i + 1 == len(rows) or rows[i + 1].startswith('<h2>')):
            continue
        out.append(row)
    return '\n'.join(out)


def _cli(argv=None):
    ap = argparse.ArgumentParser(prog='python -m text_.text_humanize_diff',
                                 description='страница «было / стало» для переписанного HTML-отчёта')
    ap.add_argument('src', help='исходный HTML')
    ap.add_argument('new', help='переписанный HTML (результат text_humanize)')
    ap.add_argument('--out', default='diff.html')
    ap.add_argument('--title', default='')
    ns = ap.parse_args(argv)
    try:
        got = text_humanize_diff_html(open(ns.src, encoding='utf-8').read(),
                                      open(ns.new, encoding='utf-8').read(), ns.title)
    except (ValueError, OSError) as exc:
        print(f'отказ: {exc}', file=sys.stderr)
        return 1
    open(ns.out, 'w', encoding='utf-8').write(got['html'])
    print(f"{ns.out}: изменено {got['changed']} из {got['total']}")
    return 0


if __name__ == '__main__':
    sys.exit(_cli())
