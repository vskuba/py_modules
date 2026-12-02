"""
Отрисовка модели схемы в Mermaid: три вида одной модели и страница HTML с находками.

| вид | функция | что видно |
|-----|---------|-----------|
| данные | `code_map_render_data` | кто пишет ключ → ключ → кто читает: передача данных между сценариями |
| обзор | `code_map_render_overview` | сценарий → чужие системы, хранилище, очередь; сценарии с находками подсвечены |
| сценарий | `code_map_render_flow` | лента действий одного входа: условия — блоками `opt`, находки — красным |

Mermaid — текст, отрисовывает его браузер (артефакт, страница `code_map_render_page`) или
`web_shot`. Подписи чистятся от символов, ломающих разбор Mermaid (`"`, `#`, `;`, `<>`).
"""
import html
import json
import re
from collections import Counter, OrderedDict
from pathlib import Path

from code_.map.code_map_render_tree import (CODE_MAP_RENDER_TREE_CSS, CODE_MAP_RENDER_TREE_JS,
                                             code_map_render_tree_html, code_map_render_tree_index)

# Сколько шагов в ленте одного сценария: длиннее — не читается, хвост сворачивается.
CODE_MAP_RENDER_STEPS = 40
# Длина подписи условия в блоке `opt`.
CODE_MAP_RENDER_COND = 60
CODE_MAP_RENDER_MERMAID = 'https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js'
_CLASSES = ('  classDef crit fill:#fdecec,stroke:#c62828,color:#5c0f0f,stroke-width:2px\n'
            '  classDef warn fill:#fff4e0,stroke:#b26a00,color:#4a2c00,stroke-width:2px\n'
            '  classDef data fill:#e8f0fc,stroke:#1f5fbf,color:#0d2a55,stroke-width:1.5px\n'
            '  classDef ext fill:#eef7ee,stroke:#2e7d32,color:#123d14\n')


def code_map_render_data(model: dict) -> str:
    """Передача данных: писатели → ключ → читатели. Пусто — сценарии ничего не передают."""
    keys = model.get('keys') or {}
    if not keys:
        return ''
    labels = {scenario['id']: scenario['label'] for scenario in model['scenarios']}
    ids = _Ids()
    lines = ['flowchart LR']
    for key, refs in keys.items():
        node = ids.get('k', key)
        lines.append(f'  {node}["{_clean(key)}"]:::data')
        for writer in OrderedDict.fromkeys(ref['scenario'] for ref in refs['write']):
            lines.append(f'  {ids.get("w", writer)}["{_clean(labels.get(writer, writer))}"] --> {node}')
        for reader in OrderedDict.fromkeys(ref['scenario'] for ref in refs['read']):
            arrow = '-. "без проверки" .->' if not all(r['safe'] for r in refs['read'] if r['scenario'] == reader) \
                else '-.->'
            lines.append(f'  {node} {arrow} {ids.get("r", reader)}["{_clean(labels.get(reader, reader))}"]')
    return '\n'.join(lines) + '\n' + _CLASSES


def code_map_render_overview(model: dict, findings: list) -> str:
    """Сценарии и чужие системы, с которыми они говорят; уровень находки — цветом сценария."""
    worst = {}
    for item in findings:
        if item['scenario'] and item['level'] in ('crit', 'warn'):
            worst.setdefault(item['scenario'], item['level'])
    ids = _Ids()
    lines = ['flowchart LR']
    for scenario in model['scenarios']:
        node = ids.get('s', scenario['id'])
        level = worst.get(scenario['label'])
        lines.append(f'  {node}["{_clean(scenario["label"])}"]' + (f':::{level}' if level else ''))
        targets = Counter()
        for step in scenario['steps']:
            if step['kind'] == 'external':
                targets[('x', step.get('url') or step['label'], step['label'])] += 1
            elif step['kind'] in ('db', 'queue'):
                targets[(step['kind'], step['kind'], 'хранилище' if step['kind'] == 'db' else 'очередь')] += 1
        for (kind, key, label), count in targets.items():
            target = ids.get(kind, key)
            edge = f'-- "×{count}" -->' if count > 1 else '-->'
            lines.append(f'  {node} {edge} {target}["{_clean(label)}"]:::ext')
    return '\n'.join(lines) + '\n' + _CLASSES


def code_map_render_flow(scenario: dict, findings: list, shared: dict) -> str:
    """Лента одного сценария: вход, данные, чужая система; условия — `opt`, находки — красным."""
    marked = {(item['file'], item['line']): item for item in findings}
    lines = ['sequenceDiagram', f'  participant S as {_clean(scenario["label"], 40)}',
             '  participant D as Данные и хранилище', '  participant X as Чужая система']
    opened, last, count = [], None, 0
    for step in scenario['steps']:
        row = _code_map_render_step(step, shared)
        if not row:
            continue
        conds = [_clean(cond, CODE_MAP_RENDER_COND) for cond in step['conds']]
        if (row, tuple(conds)) == last:
            continue
        last = (row, tuple(conds))
        common = 0
        while common < min(len(opened), len(conds)) and opened[common] == conds[common]:
            common += 1
        lines += ['  ' + '  ' * index + 'end' for index in reversed(range(common, len(opened)))]
        opened = opened[:common]
        for cond in conds[common:]:
            lines.append('  ' + '  ' * len(opened) + f'opt {cond}')
            opened.append(cond)
        pad = '  ' + '  ' * len(opened)
        finding = marked.get((step['file'], step['line']))
        if finding and finding['level'] in ('crit', 'warn'):
            color = '198,40,40' if finding['level'] == 'crit' else '178,106,0'
            lines += [f'{pad}rect rgba({color},0.14)', f'{pad}  {row}',
                      f'{pad}  Note over S: {_clean(finding["text"], 70)}', f'{pad}end']
        else:
            lines.append(pad + row)
        count += 1
        if count >= CODE_MAP_RENDER_STEPS:
            lines.append(pad + 'Note over S,X: … дальше шаги свёрнуты')
            break
    lines += ['  ' + '  ' * index + 'end' for index in reversed(range(len(opened)))]
    return '\n'.join(lines) + '\n'


def code_map_render_page(model: dict, findings: list, title: str, root: str = '', fragment: bool = False,
                         facts: dict = None) -> str:
    """Страница HTML: дерево файлов, находки, данные, обзор, ленты сценариев — Mermaid рисует браузер.

    Args:
        fragment: без `<html>`/`<head>` и без своего скрипта Mermaid — для артефакта claude.ai,
            который сам оборачивает страницу и сам рисует `<pre class="mermaid">`.
        facts: факты разбора (`funcs`, `paths`) — для дерева файлов; без них дерева нет.
    """
    shared = model.get('keys') or {}
    blocks = [('Передача данных между сценариями', 'Слева — кто пишет, в центре — данные, справа — кто читает.',
               code_map_render_data(model), ''),
              ('Сценарии и чужие системы', 'Каждый вход и то, с чем он говорит. Цвет — худшая находка.',
               code_map_render_overview(model, findings), '')]
    for index, scenario in enumerate(model['scenarios']):
        where = f'{_rel(scenario["file"], root)}:{scenario["line"]}'
        blocks.append((scenario['label'], where, code_map_render_flow(scenario, findings, shared),
                       f' id="sc-{index}" data-sc="{index}"'))
    sections = ''.join(
        f'<section{attrs}><h2>{html.escape(head)}</h2><p class="sub">{html.escape(sub)}</p>'
        f'<div class="dia"><pre class="mermaid">{html.escape(text)}</pre></div></section>'
        for head, sub, text, attrs in blocks if text)
    rows = ''.join(
        f'<tr><td><span class="pill {item["level"]}">{_LEVEL[item["level"]]}</span></td>'
        f'<td>{html.escape(item["text"])}</td><td>{html.escape(item["scenario"])}</td>'
        f'<td class="mono">{html.escape(_rel(item["file"], root))}:{item["line"]}</td></tr>' for item in findings)
    tree, data = '', ''
    if facts:
        index = code_map_render_tree_index(model, findings, facts.get('funcs') or [], facts.get('paths') or [], root)
        tree = code_map_render_tree_html(index, Path(root).name if root else 'код')
        data = ('<script type="application/json" id="code-map-data">'
                + json.dumps(index, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    body = _BODY.format(title=html.escape(title), count=len(model['scenarios']), found=len(findings),
                        rows=rows or '<tr><td colspan="4">находок нет</td></tr>', sections=sections, tree=tree,
                        data=data)
    style = '<style>' + _STYLE + CODE_MAP_RENDER_TREE_CSS + '</style>'
    script = f'<script>{CODE_MAP_RENDER_TREE_JS}</script>' if facts else ''
    if fragment:
        return f'<title>{html.escape(title)}</title>\n{style}\n{body}\n{script}\n'
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>'
            f'{style}</head><body>{body}<script src="{CODE_MAP_RENDER_MERMAID}"></script>'
            f"<script>mermaid.initialize({{startOnLoad:true, securityLevel:'strict'}});</script>{script}"
            f'</body></html>\n')


def _code_map_render_step(step: dict, shared: dict) -> str:
    kind, label = step['kind'], _clean(step['label'], 60)
    if kind == 'external':
        return f'S->>X: {label}'
    if kind == 'db':
        return f'S->>D: {label} — запись'
    if kind == 'queue':
        return f'S->>X: в очередь — {label}'
    if kind == 'throw':
        return f'S--xS: {label}'
    if kind == 'drop':
        return f'S->>S: {label}() — результат не используется'
    if kind == 'key' and step['label'] in shared:
        return f'S->>D: пишет {label}' if step['op'] == 'write' else f'D-->>S: читает {label}'
    return ''


class _Ids:
    """Короткие id узлов Mermaid: одна сущность — один id в пределах вида."""

    def __init__(self):
        self.ids = {}

    def get(self, prefix: str, key: str) -> str:
        return self.ids.setdefault((prefix, key), f'{prefix}{len(self.ids)}')


def _clean(text: str, limit: int = 80) -> str:
    text = re.sub(r'[\"#;<>{}|`]', "'", str(text)).replace('->', '→').replace('=>', '⇒')
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _rel(path: str, root: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve())) if root else path
    except ValueError:
        return path


_LEVEL = {'crit': 'дефект', 'warn': 'риск', 'minor': 'мелочь'}
_STYLE = '''
:root { --bg:#f6f7f9; --panel:#fff; --fg:#17202b; --muted:#5a6573; --line:#dde2e8; --accent:#1f5fbf;
  --hover:#eef2f7; --sel:#dce7f8; --crit:#c62828; --crit-bg:#fdecec; --warn:#b26a00; --warn-bg:#fff4e0;
  --minor:#6b6f00; --minor-bg:#f6f6dc; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#11161d; --panel:#18202a;
  --fg:#e4e9ef; --muted:#9aa6b4; --line:#2a3441; --accent:#6ea4f5; --hover:#212b37; --sel:#1d3352;
  --crit:#ff7b72; --crit-bg:#3a1d1d; --warn:#f0b75a; --warn-bg:#3a2a12; --minor:#d4d47a; --minor-bg:#2c2c16;
  color-scheme: dark; } }
:root[data-theme="dark"] { --bg:#11161d; --panel:#18202a; --fg:#e4e9ef; --muted:#9aa6b4; --line:#2a3441;
  --accent:#6ea4f5; --hover:#212b37; --sel:#1d3352; --crit:#ff7b72; --crit-bg:#3a1d1d; --warn:#f0b75a;
  --warn-bg:#3a2a12; --minor:#d4d47a; --minor-bg:#2c2c16; color-scheme: dark; }
body { background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; margin:0;
  padding-block:24px; padding-left:max(16px, env(safe-area-inset-left, 0px));
  padding-right:max(16px, env(safe-area-inset-right, 0px)); }
main { display:grid; gap:20px; min-width:0; }
h1 { margin:0; font-size:26px; } h2 { margin:0; font-size:19px; }
.sub { margin:4px 0 0; color:var(--muted); }
section { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:18px; min-width:0;
  transition:opacity .2s; scroll-margin-top:12px; }
.dia { overflow-x:auto; margin-top:12px; } .dia pre { margin:0; min-width:600px; background:transparent; }
table { border-collapse:collapse; width:100%; font-size:14px; }
td, th { text-align:left; padding:8px; border-bottom:1px solid var(--line); vertical-align:top; }
.mono { font-family:ui-monospace, monospace; font-size:12.5px; }
.pill { font:600 12px/1 ui-monospace, monospace; padding:4px 7px; border-radius:4px; }
.pill.crit { background:var(--crit-bg); color:var(--crit); } .pill.warn { background:var(--warn-bg); color:var(--warn); }
.pill.minor { background:var(--minor-bg); color:var(--minor); }
@media (prefers-reduced-motion: reduce) { section { transition:none; } }
'''
_BODY = '''<div class="layout">{tree}<main>
<header><h1>{title}</h1><p class="sub">Сценариев: {count}, находок: {found}. Схема построена по коду
(<code>code_.map.code_map</code>): каждая стрелка — строка кода, функции свёрнуты в действия.
Слева — файлы: клик показывает, что файл делает и через какие сценарии проходит.</p></header>
<section id="file-card" hidden></section>
<section><h2>Находки</h2><div class="dia"><table><thead><tr><th>Уровень</th><th>Что</th><th>Сценарий</th>
<th>Где</th></tr></thead><tbody>{rows}</tbody></table></div></section>
{sections}
</main></div>{data}'''
