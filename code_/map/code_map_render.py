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
                                             CODE_MAP_RENDER_TREE_SHAPES,
                                             code_map_render_tree_html, code_map_render_tree_index,
                                             code_map_render_tree_icon, code_map_render_tree_legend)

# Сколько шагов в ленте одного сценария: длиннее — не читается, хвост сворачивается.
CODE_MAP_RENDER_STEPS = 40
# Длина подписи условия в блоке `opt`.
CODE_MAP_RENDER_COND = 60
# Сколько имён ключей показывать в одной вершине схемы файла (остальные — «+N»).
CODE_MAP_RENDER_KEYS = 6
# Сколько шагов в полосе функции на схеме файла.
CODE_MAP_RENDER_LANE = 18
# Шагов в одном ряду полосы: длиннее — продолжение рядом ниже (схема не уезжает вбок).
CODE_MAP_RENDER_ROW = 6
CODE_MAP_RENDER_MERMAID ='https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js'
_CLASSES = ('  classDef crit fill:#fdecec,stroke:#c62828,color:#5c0f0f,stroke-width:2px\n'
            '  classDef warn fill:#fff4e0,stroke:#b26a00,color:#4a2c00,stroke-width:2px\n'
            '  classDef data fill:#e8f0fc,stroke:#1f5fbf,color:#0d2a55,stroke-width:1.5px\n'
            '  classDef ext fill:#eef7ee,stroke:#2e7d32,color:#123d14\n')
# Схемы файла и папки — компактнее общих: мельче шрифт и отступы, иначе в натуральную
# величину полоса `ApiManager.php` уходит за край, а ужатая под карточку — нечитаема.
_COMPACT = ('%%{init: {"themeVariables": {"fontSize": "13px"}, '
            '"flowchart": {"nodeSpacing": 18, "rankSpacing": 26, "padding": 6, "subGraphTitleMargin": {"top": 2, "bottom": 2}}}}%%')
_LOGIC_CLASSES = ('  classDef other fill:#f1f1f1,stroke:#9aa0a6,color:#333,stroke-dasharray:4 3\n'
                  '  classDef entry fill:#e8f0fc,stroke:#1f5fbf,color:#0d2a55,stroke-width:2px\n'
                  '  classDef fn fill:#f6f7f9,stroke:#5a6573,color:#17202b\n')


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
        lines.append(f'  {node}{_code_map_render_shape(_clean(key), "read")}')
        for writer in OrderedDict.fromkeys(ref['scenario'] for ref in refs['write']):
            lines.append(f'  {ids.get("w", writer)}["▶\u00a0{_clean(labels.get(writer, writer))}"] --> {node}')
        for reader in OrderedDict.fromkeys(ref['scenario'] for ref in refs['read']):
            arrow = '-. "без проверки" .->' if not all(r['safe'] for r in refs['read'] if r['scenario'] == reader) \
                else '-.->'
            lines.append(f'  {node} {arrow} {ids.get("r", reader)}["▶\u00a0{_clean(labels.get(reader, reader))}"]')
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
        lines.append(f'  {node}["▶\u00a0{_clean(scenario["label"])}"]' + (f':::{level}' if level else ''))
        targets = Counter()
        for step in scenario['steps']:
            if step['kind'] == 'external':
                targets[('x', step.get('url') or step['label'], step['label'])] += 1
            elif step['kind'] in ('db', 'queue'):
                targets[(step['kind'], step['kind'], 'хранилище' if step['kind'] == 'db' else 'очередь')] += 1
        for (kind, key, label), count in targets.items():
            target = ids.get(kind, key)
            edge = f'-- "×{count}" -->' if count > 1 else '-->'
            lines.append(f'  {node} {edge} {target}{_code_map_render_shape(_clean(label), kind if kind != "x" else "ext")}')
    return '\n'.join(lines) + '\n' + _CLASSES


def code_map_render_flow(scenario: dict, findings: list, shared: dict) -> str:
    """Лента одного сценария: вход, данные, чужая система; условия — `opt`, находки — красным."""
    marked = {(item['file'], item['line']): item for item in findings}
    lines = ['sequenceDiagram', f'  participant S as ▶\u00a0{_clean(scenario["label"], 40)}',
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


def code_map_render_file(model: dict, path: str, root: str = '') -> str:
    """Логика одного файла: каждая функция — полоса своих шагов по порядку исполнения.

    Полоса: что читает → кого зовёт → куда ходит → что пишет → что бросает. Перекрёстных стрелок
    между функциями нет: вызов своей функции — шаг «→ имя()», а не линия через весь лист
    (02.12 вариант «функции — вершины, вызовы — стрелки» дал клубок на `ApiManager.php`).
    Шаг под условием — пунктирная рамка; вход (▶) — первым.

    Args:
        path: файл относительно `root` (как в дереве).

    Returns:
        Mermaid `flowchart TB`; пусто — функций в файле нет.
    """
    funcs = [func for func in model.get('funcs') or [] if _rel(func['file'], root) == path]
    if not funcs:
        return ''
    by_id = {func['id']: func for func in model.get('funcs') or []}
    busy = sorted((func for func in funcs if func['acts']), key=lambda func: (not func['entry'], func['line']))
    idle = [func['name'] for func in funcs if not func['acts']]
    ids, lines, styles, previous = _Ids(), [_COMPACT, 'flowchart TB'], [], ''
    for func in busy:
        steps = _code_map_render_file_steps(func, by_id, path, root)[:CODE_MAP_RENDER_LANE]
        rows = [steps[start:start + CODE_MAP_RENDER_ROW] for start in range(0, len(steps), CODE_MAP_RENDER_ROW)] or [[]]
        for number, row in enumerate(rows):
            lane = ids.get('lane', f'{func["id"]}#{number}')
            title = f'{"▶" if func["entry"] else "ƒ"}\u00a0{_clean(func["name"])}()' if not number else '…'
            lines += [f'  subgraph {lane}["{title}"]', '    direction LR']
            chain = []
            for text, kind, cond in row:
                node = ids.get('s', f'{func["id"]}#{number}#{len(chain)}')
                lines.append(f'    {node}{_code_map_render_shape(text, kind)}')
                if cond:
                    styles.append(f'  style {node} stroke-dasharray:5 3')
                chain.append(node)
            if len(chain) > 1:
                lines.append('    ' + ' --> '.join(chain))
            lines.append('  end')
            # Длинная полоса — рядами по `CODE_MAP_RENDER_ROW` («…» — продолжение). ⚠ Ряды и полосы
            # связаны только невидимо и только подграфами: стрелка узел→узел через границу
            # подграфа отменяет его `direction LR`, и ряд встаёт столбиком.
            if previous:
                lines.append(f'  {previous} ~~~ {lane}')
            previous = lane
    if idle:
        names = ', '.join(f'{name}()' for name in idle[:8]) + (f' +{len(idle) - 8}' if len(idle) > 8 else '')
        lines.append(f'  idle["без действий: {_clean(names, 160)}"]:::other')
        if previous:
            lines.append(f'  {previous} ~~~ idle')
    return '\n'.join(lines + styles) + '\n' + _CLASSES + _LOGIC_CLASSES


def code_map_render_dir(model: dict, prefix: str, findings: list, root: str = '') -> str:
    """Логика папки: файлы со связями, вызовы между ними и выходы наружу.

    Файлы без единой связи (их зовёт каркас: билдеры, фабрики) сворачиваются в одну вершину на
    подпапку — иначе они растягивают лист и прячут главное (02.12: 8 билдеров `Request/`).

    Args:
        prefix: папка относительно `root`; пусто — корень.

    Returns:
        Mermaid `flowchart LR`; пусто — в папке нет функций.
    """
    funcs = model.get('funcs') or []
    inside = lambda rel: rel.startswith(prefix + '/') if prefix else True   # noqa: E731
    files = OrderedDict()
    for func in funcs:
        rel = _rel(func['file'], root)
        if inside(rel):
            files.setdefault(rel, []).append(func)
    if not files:
        return ''
    by_id = {func['id']: func for func in funcs}
    worst = {}
    for item in findings:
        rel = _rel(item['file'], root)
        if item['level'] in ('crit', 'warn') and rel not in worst:
            worst[rel] = item['level']
    ids, edges = _Ids(), Counter()
    linked = set()
    for rel, members in files.items():
        for func in members:
            for act in func['acts']:
                target = _code_map_render_dir_target(act, by_id, rel, files, ids, root)
                if target:
                    node, shape, inner = target
                    edges[(ids.get('file', rel), node, shape)] += 1
                    linked.update({rel, inner} - {''})
    groups = OrderedDict()
    for rel in files:
        inner = rel[len(prefix) + 1:] if prefix else rel
        groups.setdefault(inner.split('/')[0] + '/' if '/' in inner else '', []).append(rel)
    lines = [_COMPACT, 'flowchart LR']
    for group, members in groups.items():
        shown = [rel for rel in members if rel in linked]
        quiet = [rel for rel in members if rel not in linked]
        if group:
            lines += [f'  subgraph {ids.get("g", group)}["{_clean(group)}"]', '    direction TB']
        for rel in shown:
            entry = any(func['entry'] for func in files[rel])
            level = worst.get(rel) or ('entry' if entry else '')
            lines.append(f'    {ids.get("file", rel)}["{"▶\u00a0" if entry else ""}▤\u00a0{_clean(Path(rel).name)}"]'
                         + (f':::{level}' if level else ''))
        if quiet:
            names = ', '.join(Path(rel).stem for rel in quiet[:4]) + (f' +{len(quiet) - 4}' if len(quiet) > 4 else '')
            lines.append(f'    {ids.get("quiet", group)}["{len(quiet)} без связей в папке: {_clean(names, 120)}"]:::other')
        if group:
            lines.append('  end')
    for (source, target, shape), count in edges.items():
        label = f'-- "×{count}" -->' if count > 1 else '-->'
        lines.append(f'  {source} {label} {target}{shape}')
    return '\n'.join(lines) + '\n' + _CLASSES + _LOGIC_CLASSES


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
        f'<section{attrs}><h2>{code_map_render_tree_icon("entry") if attrs else ""}{html.escape(head)}</h2>'
        f'<p class="sub">{code_map_render_tree_icon("file") if attrs else ""}{html.escape(sub)}</p>'
        f'<div class="dia"><pre class="mermaid">{html.escape(text)}</pre></div></section>'
        for head, sub, text, attrs in blocks if text)
    rows = ''.join(
        f'<tr><td><span class="pill {item["level"]}">{_LEVEL[item["level"]]}</span></td>'
        f'<td>{html.escape(item["text"])}</td>'
        f'<td>{_with_icon("entry", item["scenario"]) if item["scenario"] else ""}</td>'
        f'<td class="mono">{_with_icon("file", _rel(item["file"], root) + ":" + str(item["line"]))}</td></tr>'
        for item in findings)
    tree, data = '', ''
    if facts:
        index = code_map_render_tree_index(model, findings, facts.get('funcs') or [], facts.get('paths') or [], root)
        index['mermaid'] = CODE_MAP_RENDER_MERMAID
        for path, card in index['files'].items():
            card['logic'] = code_map_render_file(model, path, root)
        for prefix, card in index['dirs'].items():
            card['logic'] = code_map_render_dir(model, prefix, findings, root)
        tree = code_map_render_tree_html(index, Path(root).name if root else 'код') + code_map_render_tree_legend()
        data = ('<script type="application/json" id="code-map-data">'
                + json.dumps(index, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    tabs = ''.join(f'<button type="button" role="tab" id="tab-btn-{key}" aria-controls="tab-{key}" '
                   f'aria-selected="{"true" if not number else "false"}">{html.escape(label)}</button>'
                   for number, (key, label) in enumerate(CODE_MAP_RENDER_TABS))
    body = _BODY.format(tabs=tabs, tabs_js=_TABS_JS,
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


def _code_map_render_file_steps(func, by_id, path, root) -> list:
    """Шаги полосы функции: (подпись, вид, под условием ли); соседние ключи одного рода — одним шагом.

    Вид — ключ `CODE_MAP_RENDER_TREE_SHAPES`: он же задаёт форму вершины и строку легенды.
    """
    steps = []
    for act in func['acts']:
        kind, cond = act['kind'], bool(act['cond'])
        if kind == 'call':
            target = by_id.get(act['target'])
            if target is None:
                continue
            if _rel(target['file'], root) == path:
                if not target['acts']:
                    continue                           # свой помощник без действий — шум полосы
                steps.append((f'→ {_clean(target["name"])}()', 'entry' if target['entry'] else 'fn', cond))
            else:
                who = f'{target["cls"]}.{target["name"]}' if target['cls'] else target['name']
                steps.append((f'↗ {_clean(who)}()', 'other', cond))
        elif kind == 'external':
            steps.append((_clean(act['label']), 'ext', cond))
        elif kind in ('db', 'queue'):
            steps.append(('запись в хранилище' if kind == 'db' else 'в очередь', kind, cond))
        elif kind == 'throw':
            steps.append((f'✖ {_clean(act["label"])}', 'throw', cond))
        elif kind == 'drop':
            steps.append((f'⚠ результат {_clean(act["label"])}() выброшен', 'drop', cond))
        elif kind == 'table':
            steps.append((f'таблица: {act["label"]} записей', 'table', cond))
        elif kind == 'key':
            op = 'write' if act['op'] == 'write' else 'read'
            head = f'{"пишет" if op == "write" else "читает"} {act["family"] or "данные"}'
            if steps and steps[-1][1] == op and steps[-1][0].startswith(head + ':'):
                names = steps[-1][0][len(head) + 2:]
                if act['label'] not in names.split(', '):
                    steps[-1] = (f'{head}: {names}, {_clean(act["label"])}', op, steps[-1][2] or cond)
                continue
            steps.append((f'{head}: {_clean(act["label"])}', op, cond))
    return [(_code_map_render_keys(text), kind, cond) for text, kind, cond in steps]


def _code_map_render_shape(text: str, kind: str) -> str:
    """Вершина Mermaid в форме своего вида: `{{"…"}}`, `[("…")]`, `[/"…"/]` … и класс цвета."""
    opener, closer, css = CODE_MAP_RENDER_TREE_SHAPES[kind][:3]
    return f'{opener}"{text}"{closer}' + (f':::{css}' if css else '')


def _code_map_render_keys(text: str) -> str:
    """Длинный список ключей в шаге — первые `CODE_MAP_RENDER_KEYS` и «+N»."""
    head, _, names = text.partition(': ')
    parts = names.split(', ') if names else []
    if len(parts) <= CODE_MAP_RENDER_KEYS:
        return text
    return f'{head}: {", ".join(parts[:CODE_MAP_RENDER_KEYS])} +{len(parts) - CODE_MAP_RENDER_KEYS}'


def _code_map_render_dir_target(act, by_id, rel, files, ids, root):
    """Куда ведёт действие файла на схеме папки: (id, форма новой вершины, файл папки или '') или None."""
    if act['kind'] == 'call' and act['target'] in by_id:
        other = _rel(by_id[act['target']]['file'], root)
        if other == rel:
            return None
        if other in files:
            return ids.get('file', other), '', other
        return ids.get('out', other), _code_map_render_shape(f'↗ {_clean(other)}', 'other'), ''
    if act['kind'] == 'external':
        return ids.get('x', act['label']), _code_map_render_shape(_clean(act['label']), 'ext'), ''
    if act['kind'] in ('db', 'queue'):
        name = 'хранилище' if act['kind'] == 'db' else 'очередь'
        return ids.get(act['kind'], name), _code_map_render_shape(name, act['kind']), ''
    return None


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


def _with_icon(icon: str, text: str) -> str:
    """Иконка и текст одним блоком: длинное имя переносится рядом с иконкой, а не под неё."""
    return f'<span class="with-ico">{code_map_render_tree_icon(icon)}<span>{html.escape(text)}</span></span>'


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
td .ico, .sub .ico { margin-right:5px; vertical-align:-3px; }
.with-ico { display:inline-flex; align-items:flex-start; gap:5px; }
.with-ico > .ico { margin:2px 0 0; flex:none; } .with-ico > span { overflow-wrap:anywhere; }
@media (prefers-reduced-motion: reduce) { section { transition:none; } }
.tab-panel { display:grid; gap:20px; min-width:0; }
.tabs { display:flex; gap:4px; border-bottom:1px solid var(--line); overflow-x:auto; }
.tabs [role=tab] { all:unset; cursor:pointer; padding:9px 16px; font-weight:600; font-size:14px; color:var(--muted);
  border-bottom:2px solid transparent; margin-bottom:-1px; white-space:nowrap; }
.tabs [role=tab]:hover { color:var(--fg); }
.tabs [role=tab]:focus-visible { outline:2px solid var(--accent); outline-offset:-2px; }
.tabs [role=tab][aria-selected=true] { color:var(--fg); border-bottom-color:var(--accent); }
'''
_BODY = '''<div class="layout">{tree}<main>
<nav class="tabs" role="tablist" aria-label="Разделы">{tabs}</nav>
<div class="tab-panel" id="tab-content" role="tabpanel" aria-labelledby="tab-btn-content">
<section id="file-card" hidden></section>
<section><h2>Находки</h2><div class="dia"><table><thead><tr><th>Уровень</th><th>Что</th><th>Сценарий</th>
<th>Где</th></tr></thead><tbody>{rows}</tbody></table></div></section>
{sections}
</div>
</main></div>{data}<script>{tabs_js}</script>'''
# Вкладки над содержимым: (id, подпись). Новая вкладка — строка здесь и панель `tab-<id>` в `_BODY`.
CODE_MAP_RENDER_TABS = (('content', 'Содержимое'),)
_TABS_JS = '''
(function () {
  var tabs = document.querySelectorAll('.tabs [role=tab]');
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      tabs.forEach(function (other) {
        var on = other === tab;
        other.setAttribute('aria-selected', on ? 'true' : 'false');
        var panel = document.getElementById(other.getAttribute('aria-controls'));
        if (panel) { panel.hidden = !on; }
      });
    });
  });
})();
'''
