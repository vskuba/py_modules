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
# Глубина раскрытия «передать работу» в общей логике папки.
CODE_MAP_RENDER_UNFOLD = 1
# Шагов в колонке пути и колонок на схеме папки (≤7 в поле зрения, ≤25–30 на лист).
CODE_MAP_RENDER_COLUMN = 7
CODE_MAP_RENDER_COLUMNS = 8
# Шагов в блок-схеме функции, методов в классе, функций файла в графе вызовов.
CODE_MAP_RENDER_FLOW = 60
CODE_MAP_RENDER_MEMBERS = 14
# Больше классов — на диаграмме только связанные, остальные заметкой.
CODE_MAP_RENDER_CLASSES = 8
# Длина условия в ромбе блок-схемы: длиннее — ромб раздувается на пол-листа.
CODE_MAP_RENDER_DIAMOND = 40
CODE_MAP_RENDER_GRAPH = 30
CODE_MAP_RENDER_MERMAID ='https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js'
_CLASSES = ('  classDef crit fill:#fdecec,stroke:#c62828,color:#5c0f0f,stroke-width:2px\n'
            '  classDef warn fill:#fff4e0,stroke:#b26a00,color:#4a2c00,stroke-width:2px\n'
            '  classDef data fill:#e8f0fc,stroke:#1f5fbf,color:#0d2a55,stroke-width:1.5px\n'
            '  classDef ext fill:#eef7ee,stroke:#2e7d32,color:#123d14\n')
# Схемы файла и папки — компактнее общих: мельче шрифт и отступы, иначе в натуральную
# величину полоса `ApiManager.php` уходит за край, а ужатая под карточку — нечитаема.
_COMPACT = ('%%{init: {"themeVariables": {"fontSize": "13px"}, '
            '"flowchart": {"nodeSpacing": 18, "rankSpacing": 26, "padding": 6, "wrappingWidth": 320, '
            '"subGraphTitleMargin": {"top": 2, "bottom": 2}}}}%%')
_LOGIC_CLASSES = ('  classDef other fill:#f1f1f1,stroke:#9aa0a6,color:#333,stroke-dasharray:4 3\n'
                  '  classDef entry fill:#e8f0fc,stroke:#1f5fbf,color:#0d2a55,stroke-width:2px\n'
                  '  classDef fn fill:#f6f7f9,stroke:#5a6573,color:#17202b\n'
                  '  classDef cond fill:#fff8e1,stroke:#9a6700,color:#3d2a00\n'
                  '  classDef hotcrit fill:#fdecec,stroke:#c62828,stroke-width:3px\n'
                  '  classDef hotwarn fill:#fff4e0,stroke:#b26a00,stroke-width:3px\n'
                  '  classDef hotminor stroke:#6b6f00,stroke-width:2.5px\n')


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


def code_map_render_flow(scenario: dict, findings: list, shared: dict, root: str = '', meta: list = None) -> str:
    """Лента одного сценария: вход, данные, чужая система; условия — `opt`, находки — красным.

    Args:
        meta: список, куда по порядку сообщений ленты кладётся расшифровка каждого
            (страница вешает её на подписи стрелок: n-я подпись — n-я запись).
    """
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
        if meta is not None:
            meta.append(_meta(step['label'], step['kind'] if step['kind'] != 'key' else step.get('op', 'read'),
                              _rel(step['file'], root), step['line'],
                              [f"в функции {step['via'].split('::')[-1]}()"]
                              + [f'при условии: {_clean(cond, 120)}' for cond in step['conds']]))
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


def code_map_render_file(model: dict, path: str, root: str = '', meta: dict = None, only: str = '') -> str:
    """Логика одного файла: каждая функция — полоса своих шагов по порядку исполнения.

    Полоса: что читает → кого зовёт → куда ходит → что пишет → что бросает. Перекрёстных стрелок
    между функциями нет: вызов своей функции — шаг «→ имя()», а не линия через весь лист
    (02.12 вариант «функции — вершины, вызовы — стрелки» дал клубок на `ApiManager.php`).
    Шаг под условием — пунктирная рамка; вход (▶) — первым.

    Args:
        path: файл относительно `root` (как в дереве).
        meta: словарь, куда кладётся расшифровка вершин {id вершины: запись `_meta`}.
        only: id функции — только её полоса (логика одной функции в средней колонке блока).

    Returns:
        Mermaid `flowchart TB`; пусто — функций в файле нет.
    """
    meta = {} if meta is None else meta
    funcs = [func for func in model.get('funcs') or [] if _rel(func['file'], root) == path
             and (not only or func['id'] == only)]
    if not funcs:
        return ''
    by_id = {func['id']: func for func in model.get('funcs') or []}
    busy = sorted((func for func in funcs if func['acts']), key=lambda func: (not func['entry'], func['line']))
    ids, lines, styles, previous = _Ids(), [_COMPACT, 'flowchart TB'], [], ''
    for func in busy:
        plain = (model.get('plain') or {}).get('funcs', {}).get(func['id'])
        steps = (_code_map_render_plain_steps(plain) if plain
                 else _code_map_render_steps(func, by_id, path, root))[:CODE_MAP_RENDER_LANE]
        # Одна функция (средняя колонка блока, она узкая) — шаги сверху вниз одним столбцом.
        # Шаги функции — столбцом сверху вниз, функции — друг под другом: страница листается только
        # по вертикали, вбок схема не уезжает (просьба 03.12).
        rows = [steps]
        for number, row in enumerate(rows):
            lane = ids.get('lane', f'{func["id"]}#{number}')
            title = f'{"▶" if func["entry"] else "ƒ"}\u00a0{_clean(func["name"])}()' if not number else '…'
            meta[lane] = _code_map_render_func_meta(func, by_id, root, plain)
            lines += [f'  subgraph {lane}["{title}"]', '    direction TB']
            chain = []
            for step in row:
                node = ids.get('s', f'{func["id"]}#{number}#{len(chain)}')
                lines.append(f'    {node}{_code_map_render_shape(step["text"], step["kind"])}')
                meta[node] = _code_map_render_step_meta(step, func, path)
                styles += _code_map_render_mark(node, step, path, model.get('marks'), meta[node])
                if step['cond']:
                    styles.append(f'  style {node} stroke-dasharray:5 3')
                chain.append(node)
            if len(chain) > 1:
                lines.append('    ' + ' --> '.join(chain))
            lines.append('  end')
            # ⚠ Полосы связаны только невидимо и только подграфами: стрелка узел→узел через
            # границу подграфа отменяет его `direction`.
            if previous:
                lines.append(f'  {previous} ~~~ {lane}')
            previous = lane
    # Функции без логики (конструкторы, пустые геттеры) не рисуются: занимают место, смысла нет.
    return '\n'.join(lines + styles) + '\n' + _CLASSES + _LOGIC_CLASSES


def code_map_render_dir_logic(model: dict, prefix: str, root: str = '', meta: dict = None) -> str:
    """Общая логика папки: шаги всех её файлов, сведённые в одну схему.

    Последовательности шагов — по каждому сценарию, проходящему через папку (только шаги её файлов),
    и по функциям папки, которых не достигает ни один сценарий (их зовёт каркас: билдеры). Одинаковые
    шаги — одна вершина, стрелка — «что за чем идёт» (×N — встречается в N местах). Вызовы между
    файлами — внутренняя проводка, в общую логику не входят: остаются только действия.

    Returns:
        Mermaid `flowchart TB`; пусто — в папке нет действий.
    """
    meta = {} if meta is None else meta
    inside = lambda path: (not prefix or _rel(path, root).startswith(prefix + '/'))   # noqa: E731
    shared = model.get('keys') or {}
    by_id = {func['id']: func for func in model.get('funcs') or []}
    described = (model.get('plain') or {}).get('funcs') or {}
    if described:
        sequences = _code_map_render_dir_plain(model, described, by_id, inside, root)
        return _code_map_render_dir_columns(sequences, meta) if sequences else ''
    sequences, reached = [], set()
    for scenario in model['scenarios']:
        steps = [step for step in scenario['steps'] if inside(step['file'])]
        reached.update(step['via'] for step in steps)
        row = [item for item in (_code_map_render_dir_step(step, shared, root) for step in steps) if item]
        if row:
            sequences.append((scenario['label'], row))
    for func in model.get('funcs') or []:
        if not inside(func['file']) or func['id'] in reached or not func['acts']:
            continue
        path = _rel(func['file'], root)
        row = [dict(step, where=f'{path}:{step["line"]}', via=func['name'])
               for step in _code_map_render_steps(func, by_id, path, root) if step['kind'] not in ('fn', 'other', 'entry')]
        if row:
            sequences.append((f'{func["cls"] + "." if func["cls"] else ""}{func["name"]}() — зовёт каркас', row))
    if not sequences:
        return ''
    return _code_map_render_dir_merge(sequences, meta)


def _code_map_render_dir_columns(sequences: list, meta: dict) -> str:
    """Логика папки «силуэтом» (DRAKON): путь — колонка сверху вниз, до 7 шагов, колонки рядом.

    Слить всё в один граф нельзя: у корня Nuvei вышло больше сотни вершин и петли — нечитаемо
    (правило: ≤7 шагов в поле зрения, ≤25–30 на лист, линии не пересекаются). Колонка — суть пути
    заголовком и его шаги словами; лишние колонки — заметкой.
    """
    ids, lines, styles, previous = _Ids(), [_COMPACT, 'flowchart TB'], [], ''
    shown = sequences[:CODE_MAP_RENDER_COLUMNS]
    for index, (label, row) in enumerate(shown):
        lane = ids.get('p', str(index))
        lines += [f'  subgraph {lane}["▶\u00a0{_clean(label, 60)}"]', '    direction TB']
        meta[lane] = _meta(label, 'entry', '', 0, [step['text'] for step in row])
        chain = []
        for number, step in enumerate(row[:CODE_MAP_RENDER_COLUMN]):
            node = ids.get('s', f'{index}|{number}')
            lines.append(f'    {node}{_code_map_render_shape(step["text"], step["kind"])}')
            where, _, line = step['where'].rpartition(':')
            meta[node] = _meta(step['text'], step['kind'], where, int(line) if line.isdigit() else 0,
                               [f'если {cond}' for cond in step['conds']] + [f'в пути: {label}'])
            if step.get('plain'):
                meta[node]['model'] = True
            if step['cond']:
                styles.append(f'  style {node} stroke-dasharray:5 3')
            chain.append(node)
        if len(row) > CODE_MAP_RENDER_COLUMN:
            node = ids.get('more', str(index))
            lines.append(f'    {node}["… ещё шагов: {len(row) - CODE_MAP_RENDER_COLUMN}"]:::other')
            meta[node] = _meta('ещё шаги', 'fn', '', 0, [step['text'] for step in row[CODE_MAP_RENDER_COLUMN:]])
            chain.append(node)
        if len(chain) > 1:
            lines.append('    ' + ' --> '.join(chain))
        lines.append('  end')
        if previous:
            lines.append(f'  {previous} ~~~ {lane}')
        previous = lane
    return '\n'.join(lines + styles) + '\n' + _CLASSES + _LOGIC_CLASSES


def _code_map_render_dir_merge(sequences: list, meta: dict) -> str:
    """Свести последовательности шагов в одну схему: одинаковый шаг — одна вершина, ×N на стрелках."""
    ids, edges, nodes = _Ids(), Counter(), OrderedDict()
    for label, row in sequences:
        previous = 'st'
        for step in row:
            key = (step['kind'], step['text'])
            node = ids.get('n', f'{key}')
            item = nodes.setdefault(node, {'step': step, 'where': [], 'from': []})
            item['where'].append(f'{step["where"]} — {step["via"]}()')
            item['from'].append(label)
            if node != previous:
                edges[(previous, node)] += 1
            # Исключение и выброшенная проверка — боковой выход, а не шаг пути: после броска работа
            # не продолжается (иначе «токен → ✖ → initPayment» и петли по всей схеме).
            if step['kind'] not in ('throw', 'drop'):
                previous = node
        edges[(previous, 'en')] += 1
    lines = [_COMPACT, 'flowchart TB', f'  st(["▶ вход: {len(sequences)} путей"]):::entry']
    meta['st'] = _meta('входы папки', 'entry', '', 0, [label for label, _ in sequences])
    for node, item in nodes.items():
        step = item['step']
        lines.append(f'  {node}{_code_map_render_shape(step["text"], step["kind"])}')
        first = item['where'][0].split(' — ')[0]
        where, _, line = first.rpartition(':')
        meta[node] = _meta(step['text'], step['kind'], where, int(line) if line.isdigit() else 0,
                           ['встречается в путях:'] + list(OrderedDict.fromkeys(item['from']))[:8]
                           + ([f'мест в коде: {len(set(item["where"]))}'] if len(set(item['where'])) > 1 else []))
        if step.get('plain'):
            meta[node]['model'] = True
    lines.append('  en(["конец"]):::fn')
    meta['en'] = _meta('конец', 'fn', '', 0, ['исход возвращается вызывающему (каркасу)'])
    for (source, target), count in edges.items():
        lines.append(f'  {source} -- "×{count}" --> {target}' if count > 1 else f'  {source} --> {target}')
    return '\n'.join(lines) + '\n' + _CLASSES + _LOGIC_CLASSES


def code_map_render_flowchart(func: dict, by_id: dict, root: str = '', meta: dict = None, plain: dict = None,
                              marks: dict = None) -> str:
    """Блок-схема одной функции: шаги по порядку, условия — ромбы с ветками «да» / «нет».

    Строится по условиям шагов (`conds`): условие появилось — ромб и ветка «да», кончилось —
    ветка «нет» из ромба идёт к следующему шагу после блока. Исключение обрывает ветку.

    Returns:
        Mermaid `flowchart TB`; пусто — у функции нет шагов.
    """
    meta = {} if meta is None else meta
    path = _rel(func['file'], root)
    # Есть суть простыми словами — блок-схема из неё: шаги и условия словами, без имён из кода.
    steps = (_code_map_render_plain_steps(plain) if plain
             else _code_map_render_steps(func, by_id, path, root, helpers=True))[:CODE_MAP_RENDER_FLOW]
    ids, lines = _Ids(), [_COMPACT, 'flowchart TB']
    lines.append(f'  st(["{"▶" if func["entry"] else "ƒ"} {_clean(func["name"])}()"]):::entry')
    meta['st'] = _code_map_render_func_meta(func, by_id, root, plain)
    stack, tails = [], [('st', '')]
    for index, step in enumerate(steps):
        # Проверка с условием — один ромб («идентификатор не найден?»), а не ромб и следом ещё
        # ромб «проверяет наличие…» (так рисовалось 02.12).
        if step['kind'] == 'cond' and step['conds']:
            while stack:
                tails.append((stack.pop()[1], 'нет'))
            decision = ids.get('d', f'{index}|check')
            lines.append(f'  {decision}{{"{_clean(step["conds"][0], CODE_MAP_RENDER_DIAMOND)}?"}}:::cond')
            meta[decision] = _code_map_render_step_meta(step, func, path)
            lines += _code_map_render_mark(decision, step, path, marks, meta[decision])
            lines += _code_map_render_edges(tails, decision)
            tails = [(decision, '')]
            continue
        conds = [_clean(cond, CODE_MAP_RENDER_DIAMOND) for cond in step['conds']]
        common = 0
        while common < min(len(stack), len(conds)) and stack[common][0] == conds[common]:
            common += 1
        while len(stack) > common:
            tails.append((stack.pop()[1], 'нет'))
        for cond in conds[common:]:
            decision = ids.get('d', f'{index}|{cond}')
            lines.append(f'  {decision}{{"{cond}?"}}:::cond')
            full = step['conds'][len(stack)] if len(stack) < len(step['conds']) else cond
            meta[decision] = _meta(_clean(full, 300), 'cond', path, step['line'], ['да — идём по стрелке «да»', 'нет — пропускаем ветку'])
            lines += _code_map_render_edges(tails, decision)
            tails = [(decision, 'да')]
            stack.append((cond, decision))
        node = ids.get('s', str(index))
        lines.append(f'  {node}{_code_map_render_shape(step["text"], step["kind"])}')
        meta[node] = _code_map_render_step_meta(step, func, path)
        lines += _code_map_render_mark(node, step, path, marks, meta[node])
        lines += _code_map_render_edges(tails, node)
        tails = [] if step['kind'] == 'throw' else [(node, '')]
    while stack:
        tails.append((stack.pop()[1], 'нет'))
    lines.append('  en(["конец"]):::fn')
    meta['en'] = _meta('конец функции', 'fn', path, func['line'], ['возврат вызывающему'])
    lines += _code_map_render_edges(tails, 'en')
    return '\n'.join(lines) + '\n' + _CLASSES + _LOGIC_CLASSES


def code_map_render_classes(funcs: list, by_id: dict, root: str = '', meta: dict = None) -> str:
    """Диаграмма классов выбранного: классы с методами (+ публичный, − закрытый) и кто кого зовёт.

    Функции без класса (модуль Python, JS) — псевдокласс с именем файла и пометкой «модуль».

    Returns:
        Mermaid `classDiagram`; пусто — функций нет.
    """
    meta = {} if meta is None else meta
    if not funcs:
        return ''
    ids, groups = _Ids(), OrderedDict()
    for func in funcs:
        groups.setdefault((_rel(func['file'], root), func['cls']), []).append(func)
    # Много классов — только связанные (кто-то зовёт или его зовут): несвязанные встают в один ряд
    # и уводят лист вбок (02.12: 30 классов Nuvei — три видны, остальные за краем). Они — заметкой.
    quiet = []
    if len(groups) > CODE_MAP_RENDER_CLASSES:
        linked = _code_map_render_linked(groups, by_id, root)
        quiet = [key for key in groups if key not in linked]
        groups = OrderedDict((key, members) for key, members in groups.items() if key in linked)
    lines = ['classDiagram']
    if quiet:
        names = ', '.join(cls or Path(rel).stem for rel, cls in quiet[:6]) + (f' +{len(quiet) - 6}' if len(quiet) > 6 else '')
        lines.append(f'  note "ещё {len(quiet)} без связей: {_clean(names, 140)}"')
    calls = Counter()
    for (rel, cls), members in groups.items():
        node = ids.get('C', f'{rel}|{cls}')
        name = cls or Path(rel).stem
        lines.append(f'  class {node}["{_clean(name, 60)}"] {{')
        if not cls:
            lines.append('    <<модуль>>')
        for func in members[:CODE_MAP_RENDER_MEMBERS]:
            mark = '+' if func['public'] else '-'
            lines.append(f'    {mark}{_code_map_render_member(func["name"])}()')
        if len(members) > CODE_MAP_RENDER_MEMBERS:
            lines.append(f'    +ещё_{len(members) - CODE_MAP_RENDER_MEMBERS}()')
        lines.append('  }')
        meta[node] = _meta(name, 'class', rel, members[0]['line'],
                           [f'методов: {len(members)}'] + [f'{"▶ " if func["entry"] else ""}{func["name"]}()'
                                                          for func in members[:12]], file=rel)
        for func in members:
            for act in func['acts']:
                target = by_id.get(act.get('target') or '')
                if act['kind'] == 'call' and target is not None:
                    key = (_rel(target['file'], root), target['cls'])
                    if key != (rel, cls):
                        calls[(node, key)] += 1
    for (source, key), count in calls.items():
        target = ids.get('C', f'{key[0]}|{key[1]}')
        if key not in groups:
            lines.append(f'  class {target}["{_clean(key[1] or Path(key[0]).stem, 60)}"]')
            meta[target] = _meta(key[1] or Path(key[0]).stem, 'class', key[0], 0, ['вне выбранного'], file=key[0])
        lines.append(f'  {source} ..> {target} : зовёт{f" ×{count}" if count > 1 else ""}')
    return '\n'.join(lines) + '\n'


def code_map_render_calls(funcs: list, by_id: dict, root: str = '', meta: dict = None) -> str:
    """Граф вызовов выбранного: функции группами по файлам и кто кого зовёт (×N).

    Функции без единого вызова в выбранном не рисуются; вызов наружу — серым пунктиром.

    Returns:
        Mermaid `flowchart LR`; пусто — вызовов нет.
    """
    meta = {} if meta is None else meta
    mine = {func['id'] for func in funcs}
    edges = Counter()
    for func in funcs:
        for act in func['acts']:
            if act['kind'] == 'call' and act.get('target') in by_id and act['target'] != func['id']:
                edges[(func['id'], act['target'])] += 1
    if not edges:
        return ''
    linked = {source for source, _ in edges} | {target for _, target in edges}
    ids, files = _Ids(), OrderedDict()
    for func in funcs:
        if func['id'] in linked:
            files.setdefault(_rel(func['file'], root), []).append(func)
    lines = [_COMPACT, 'flowchart LR']
    for rel, members in files.items():
        group = ids.get('g', rel)
        lines += [f'  subgraph {group}["▤ {_clean(Path(rel).name)}"]', '    direction TB']
        meta[group] = _code_map_render_file_meta(rel, members)
        for func in members[:CODE_MAP_RENDER_GRAPH]:
            node = ids.get('f', func['id'])
            lines.append(f'    {node}("{"▶" if func["entry"] else "ƒ"} {_clean(func["name"])}()")'
                         f':::{"entry" if func["entry"] else "fn"}')
            meta[node] = _code_map_render_func_meta(func, by_id, root)
        lines.append('  end')
    for (source, target), count in edges.items():
        if target not in mine:
            other = by_id[target]
            who = f'{other["cls"]}.{other["name"]}' if other['cls'] else other['name']
            lines.append(f'  {ids.get("o", target)}("↗ {_clean(who)}()"):::other')
            meta[ids.get('o', target)] = _code_map_render_func_meta(other, by_id, root)
        label = f'-- "×{count}" -->' if count > 1 else '-->'
        lines.append(f'  {ids.get("f", source)} {label} {ids.get("f" if target in mine else "o", target)}')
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
    # Обзор и передача данных на страницу не идут (убраны по просьбе 02.12: повторяют вкладки);
    # они остаются файлами `overview.mmd` и `data.mmd`.
    rows = ''.join(
        f'<tr><td><span class="pill {item["level"]}">{_LEVEL[item["level"]]}</span></td>'
        f'<td>{html.escape(item["text"])}</td>'
        f'<td>{_with_icon("entry", item["scenario"]) if item["scenario"] else ""}</td>'
        f'<td class="mono">{_with_icon("file", _rel(item["file"], root) + ":" + str(item["line"]))}</td></tr>'
        for item in findings)
    tree, data = '', ''
    if facts:
        index = code_map_render_tree_index(model, findings, facts.get('funcs') or [], facts.get('paths') or [], root)
        _code_map_render_views(index, model, findings, root)
        tree = code_map_render_tree_html(index, Path(root).name if root else 'код') + code_map_render_tree_legend()
        data = ('<script type="application/json" id="code-map-data">'
                + json.dumps(index, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    tabs = ''.join(f'<button type="button" role="tab" data-tab="{key}" '
                   f'aria-selected="{"true" if not number else "false"}">{html.escape(label)}</button>'
                   for number, (key, label) in enumerate(CODE_MAP_RENDER_TABS))
    body = _BODY.format(tabs=tabs, rows=rows or '<tr><td colspan="4">находок нет</td></tr>',
                        tree=tree, data=data)
    style = '<style>' + _STYLE + CODE_MAP_RENDER_TREE_CSS + '</style>'
    script = f'<script>{CODE_MAP_RENDER_TREE_JS}</script>' if facts else ''
    if fragment:
        return f'<title>{html.escape(title)}</title>\n{style}\n{body}\n{script}\n'
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>'
            f'{style}</head><body>{body}<script src="{CODE_MAP_RENDER_MERMAID}"></script>'
            f"<script>mermaid.initialize({{startOnLoad:true, securityLevel:'strict'}});</script>{script}"
            f'</body></html>\n')


def _code_map_render_views(index: dict, model: dict, findings: list, root: str) -> None:
    """Схемы всех видов для дерева: на файл и папку — содержимое, классы, граф вызовов; на функцию —
    блок-схема; на сценарий — последовательность. Каждая — {'text', 'meta'} для клика по вершине."""
    funcs = model.get('funcs') or []
    by_id = {func['id']: func for func in funcs}
    shared = model.get('keys') or {}
    plain = model.get('plain') or {}
    described = plain.get('funcs') or {}
    index['mermaid'] = CODE_MAP_RENDER_MERMAID
    # Находки — на шаги схем: строка находки внутри строк шага — шаг подсвечен, в расшифровке «⚠».
    marks = {}
    for item in findings:
        marks.setdefault(f'{_rel(item["file"], root)}:{item["line"]}', item)
    model['marks'] = marks
    index['flows'] = {}
    for func in funcs:
        if func['acts'] or func['entry']:
            meta = {}
            text = code_map_render_flowchart(func, by_id, root, meta, described.get(func['id']), marks)
            who = f'{func["cls"]}.{func["name"]}' if func['cls'] else func['name']
            lane_meta = {}
            lane = code_map_render_file(model, _rel(func['file'], root), root, lane_meta, only=func['id'])
            index['flows'][func['id']] = {'text': text, 'meta': meta, 'label': f'{who}()', 'entry': func['entry'],
                                          'name': func['name'], 'cls': func['cls'], 'file': _rel(func['file'], root),
                                          'line': func['line'], 'lane': {'text': lane, 'meta': lane_meta}}
    # Имена сценариев для человека — суть входа словами, где она есть (имя метода — только без неё).
    index['scenarios'] = [(described.get(scenario['id']) or {}).get('summary') or scenario['label']
                          for scenario in model['scenarios']]
    index['seqs'] = []
    for scenario in model['scenarios']:
        meta = []
        text = code_map_render_flow(scenario, findings, shared, root, meta)
        index['seqs'].append({'text': text, 'meta': meta,
                              'label': (described.get(scenario['id']) or {}).get('summary') or scenario['label'],
                              'file': _rel(scenario['file'], root), 'line': scenario['line']})

    def views(own, content):
        content_meta, classes_meta, calls_meta = {}, {}, {}
        return {'content': {'text': content(content_meta), 'meta': content_meta},
                'classes': {'text': code_map_render_classes(own, by_id, root, classes_meta), 'meta': classes_meta},
                'calls': {'text': code_map_render_calls(own, by_id, root, calls_meta), 'meta': calls_meta}}

    for path, card in index['files'].items():
        own = [func for func in funcs if _rel(func['file'], root) == path]
        card['views'] = views(own, lambda meta, path=path: code_map_render_file(model, path, root, meta))
        card['fns'] = _code_map_render_fns(own, index['flows'])
        card['about'] = (plain.get('files') or {}).get(path, '')
    for prefix, card in index['dirs'].items():
        own = [func for func in funcs if not prefix or _rel(func['file'], root).startswith(prefix + '/')]
        card['views'] = views(own, lambda meta, prefix=prefix: code_map_render_dir_logic(model, prefix, root, meta))
        card['fns'] = _code_map_render_fns(own, index['flows'])
        card['about'] = (plain.get('dirs') or {}).get(prefix, '')


def _code_map_render_fns(own: list, flows: dict) -> list:
    """Функции для переключателя блок-схемы: входы первыми, потом с действиями — по порядку в коде."""
    ranked = sorted((func for func in own if func['id'] in flows), key=lambda func: (not func['entry'], func['line']))
    return [func['id'] for func in ranked]


def _meta(title, kind, where='', line=0, details=None, fn='', file='') -> dict:
    """Расшифровка вершины для страницы: заголовок, вид, место в коде, подробности, переходы.

    Args:
        where: файл, где элемент лежит (строка `line` в нём); `file` — файл, который открыть кнопкой;
            `fn` — функция, чью блок-схему показать кнопкой.
    """
    item = {'t': str(title), 'k': kind, 'f': where, 'l': line, 'd': [str(row) for row in (details or [])]}
    if fn:
        item['fn'] = fn
    if file:
        item['file'] = file
    return item


def _code_map_render_dir_plain(model, described, by_id, inside, root) -> list:
    """Пути папки из сути простыми словами: вход → его шаги; «передать работу» своей функции —
    раскрывается её шагами (если она в папке и описана). Функции, до которых не доходит ни один
    путь (их зовёт каркас), — свои пути."""
    sequences, reached = [], set()

    def unfold(fid, depth, stack):
        func, plain = by_id.get(fid), described.get(fid)
        reached.add(fid)
        out = []
        for step in _code_map_render_plain_steps(plain):
            callee = ''
            if step['kind'] == 'fn':
                calls = [act['target'] for act in func['acts'] if act['kind'] == 'call'
                         and act['line'] in step['lines'] and act.get('target') in described]
                callee = next((target for target in calls if target not in stack
                               and inside(by_id[target]['file'])), '')
            if callee and depth < CODE_MAP_RENDER_UNFOLD and len(out) < CODE_MAP_RENDER_COLUMN:
                out += unfold(callee, depth + 1, stack | {callee})
                continue
            out.append(dict(step, where=f'{_rel(func["file"], root)}:{step["line"]}', via=func['name']))
        return out

    entries = [func for func in model.get('funcs') or [] if func['entry'] and func['id'] in described and inside(func['file'])]
    for func in entries:
        sequences.append((described[func['id']]['summary'], unfold(func['id'], 0, {func['id']})))
    called = {act['target'] for func in model.get('funcs') or [] for act in func['acts'] if act['kind'] == 'call'}
    for fid, plain in described.items():
        func = by_id.get(fid)
        if func and fid not in reached and fid not in called and inside(func['file']):
            sequences.append((plain['summary'], unfold(fid, 0, {fid})))
    return [(label, row) for label, row in sequences if row]


def _code_map_render_dir_step(step, shared, root):
    """Шаг сценария → шаг общей логики папки: действие с подписью и местом; ключ — только переданный."""
    kind, label = step['kind'], _clean(step['label'], 60)
    where, via = f'{_rel(step["file"], root)}:{step["line"]}', step['via'].split('::')[-1]
    if kind == 'external':
        return {'kind': 'ext', 'text': label, 'where': where, 'via': via, 'line': step['line']}
    if kind in ('db', 'queue'):
        return {'kind': kind, 'text': 'запись в хранилище' if kind == 'db' else 'в очередь', 'where': where, 'via': via,
                'line': step['line']}
    if kind == 'throw':
        return {'kind': 'throw', 'text': f'✖ {label}', 'where': where, 'via': via, 'line': step['line']}
    if kind == 'drop':
        return {'kind': 'drop', 'text': f'⚠ результат {label}() выброшен', 'where': where, 'via': via, 'line': step['line']}
    if kind == 'key' and step['label'] in shared:
        op = 'write' if step['op'] == 'write' else 'read'
        return {'kind': op, 'text': f'{"пишет" if op == "write" else "читает"} {label}', 'where': where, 'via': via,
                'line': step['line']}
    return None


def _code_map_render_func_meta(func, by_id, root, plain: dict = None) -> dict:
    """Расшифровка функции: суть простыми словами (вход, выход, шаги) или, без неё, действия по разбору."""
    where = _rel(func['file'], root)
    if plain:
        item = _meta(plain['summary'], 'entry' if func['entry'] else 'function', where, func['line'],
                     [step['do'] + (f' — если {_code_map_render_if(step["if"])}' if step['if'] else '') for step in plain['steps']],
                     fn=func['id'], file=where)
        item.update({'in': plain['input'], 'out': plain['output'], 'model': True})
        return item
    rows = ['вход: её зовёт каркас (контроллер, очередь, CLI)'] if func['entry'] else []
    for act in func['acts'][:12]:
        kind = act['kind']
        if kind == 'call' and act.get('target') in by_id:
            target = by_id[act['target']]
            rows.append(f'зовёт {target["cls"] + "." if target["cls"] else ""}{target["name"]}()')
        elif kind == 'key':
            rows.append(f'{"пишет" if act["op"] == "write" else "читает"} {act["family"]}.{act["label"]}')
        elif kind in _KIND_WORDS:
            rows.append(f'{_KIND_WORDS[kind]}: {act["label"]}')
    if len(func['acts']) > 12:
        rows.append(f'… ещё действий: {len(func["acts"]) - 12}')
    who = f'{func["cls"]}.{func["name"]}' if func['cls'] else func['name']
    return _meta(f'{who}()', 'entry' if func['entry'] else 'function', where, func['line'],
                 rows or ['действий нет'], fn=func['id'], file=where)


def _code_map_render_step_meta(step, func, path) -> dict:
    """Расшифровка шага: что он делает и при каком условии — словами; место в коде — только ссылкой."""
    rows = [f'если {_code_map_render_if(_clean(cond, 160))}' for cond in step['conds']]
    item = _meta(step['text'], step['kind'], path, step['line'], rows, fn=step.get('target') or '')
    if step.get('plain'):
        item['model'] = True
    return item


def _code_map_render_file_meta(rel, members) -> dict:
    entries = [func['name'] + '()' for func in members if func['entry']]
    acts = sum(len(func['acts']) for func in members)
    rows = [f'функций: {len(members)}, действий: {acts}'] + [f'вход: {name}' for name in entries]
    return _meta(Path(rel).name, 'file', rel, 0, rows, file=rel)



def _code_map_render_linked(groups, by_id, root) -> set:
    """Классы (файл, класс), у которых есть вызов к другому классу или от другого класса."""
    linked = set()
    for key, members in groups.items():
        for func in members:
            for act in func['acts']:
                target = by_id.get(act.get('target') or '')
                if act['kind'] == 'call' and target is not None:
                    other = (_rel(target['file'], root), target['cls'])
                    if other != key:
                        linked.update({key, other})
    return linked


def _code_map_render_mark(node, step, path, marks, item) -> list:
    """Находка разбора на шаге схемы: строка находки среди строк шага — подсветка уровнем и «⚠» в
    расшифровке. Так дефект виден на самой картинке («проверяет подпись» — а результат выброшен)."""
    if not marks:
        return []
    found = [marks[key] for line in (step.get('lines') or [step['line']]) for key in [f'{path}:{line}'] if key in marks]
    worst = next((level for level in ('crit', 'warn', 'minor') if any(f['level'] == level for f in found)), '')
    if not worst:
        return []
    item['d'] = [f'⚠ {_LEVEL[f["level"]]}: {f["text"]}' for f in found] + item['d']
    item['lvl'] = worst
    # Класс, а не `style`: цвет блоков страница перекрашивает под тему, и подсветка находки должна
    # пережить перекраску (класс `hot*` главнее вида шага).
    return [f'  class {node} hot{worst}']


def _code_map_render_if(text: str) -> str:
    """Условие без своего «если»: модель пишет «если опция есть», а подпись добавляет «если» сама."""
    return re.sub(r'^(если|if)\s+', '', text, flags=re.I)


def _code_map_render_edges(tails, target) -> list:
    return [f'  {source} -->|{label}| {target}' if label else f'  {source} --> {target}' for source, label in tails]


def _code_map_render_member(name: str) -> str:
    """Имя метода для `classDiagram`: только буквы, цифры и `_` (иначе разбор ломается)."""
    return re.sub(r'\W', '_', name) or '_'


def _code_map_render_plain_steps(plain: dict) -> list:
    """Шаги функции простыми словами (`code_map_describe`) в том же виде, что шаги разбора."""
    steps = []
    for step in plain.get('steps') or []:
        kind = _PLAIN_KINDS.get(step['kind'], 'fn')
        text = _clean(('✖ ' if kind == 'throw' else '↩ ' if kind == 'ret' else '') + step['do'], 70)
        steps.append({'text': text, 'kind': kind, 'cond': bool(step['if']), 'conds': [step['if']] if step['if'] else [],
                      'line': step['lines'][0], 'lines': step['lines'], 'target': '', 'plain': True})
    return steps


def _code_map_render_steps(func, by_id, path, root, helpers: bool = False) -> list:
    """Шаги функции: {'text', 'kind', 'cond', 'conds', 'line', 'target'}; соседние ключи одного рода — одним.

    Вид (`kind`) — ключ `CODE_MAP_RENDER_TREE_SHAPES`: он задаёт форму вершины и строку легенды.
    `helpers` — оставлять ли вызовы своих функций без действий (в блок-схеме нужны, в полосе шум).
    """
    steps = []
    for act in func['acts']:
        kind = act['kind']
        conds = act.get('conds') or ([act['cond']] if act.get('cond') else [])
        step = {'cond': bool(conds), 'conds': conds, 'line': act['line'], 'target': ''}
        if kind == 'call':
            target = by_id.get(act['target'])
            if target is None:
                continue
            step['target'] = target['id']
            if _rel(target['file'], root) == path:
                if not target['acts'] and not helpers:
                    continue                           # свой помощник без действий — шум полосы
                steps.append(dict(step, text=f'→ {_clean(target["name"])}()', kind='entry' if target['entry'] else 'fn'))
            else:
                who = f'{target["cls"]}.{target["name"]}' if target['cls'] else target['name']
                steps.append(dict(step, text=f'↗ {_clean(who)}()', kind='other'))
        elif kind == 'external':
            steps.append(dict(step, text=_clean(act['label']), kind='ext'))
        elif kind in ('db', 'queue'):
            steps.append(dict(step, text='запись в хранилище' if kind == 'db' else 'в очередь', kind=kind))
        elif kind == 'throw':
            steps.append(dict(step, text=f'✖ {_clean(act["label"])}', kind='throw'))
        elif kind == 'drop':
            steps.append(dict(step, text=f'⚠ результат {_clean(act["label"])}() выброшен', kind='drop'))
        elif kind == 'table':
            steps.append(dict(step, text=f'таблица: {act["label"]} записей', kind='table'))
        elif kind == 'key':
            op = 'write' if act['op'] == 'write' else 'read'
            head = f'{"пишет" if op == "write" else "читает"} {act["family"] or "данные"}'
            last = steps[-1] if steps else None
            if last and last['kind'] == op and last['text'].startswith(head + ':') and last['conds'] == conds:
                names = last['text'][len(head) + 2:]
                if act['label'] not in names.split(', '):
                    last['text'] = f'{head}: {names}, {_clean(act["label"])}'
                continue
            steps.append(dict(step, text=f'{head}: {_clean(act["label"])}', kind=op))
    for step in steps:
        step['text'] = _code_map_render_keys(step['text'])
    return steps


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
# Вид шага простыми словами (`code_map_describe`) → вид вершины (`CODE_MAP_RENDER_TREE_SHAPES`).
_PLAIN_KINDS = {'call': 'fn', 'send': 'ext', 'save': 'db', 'read': 'read', 'write': 'write', 'check': 'cond',
                'error': 'throw', 'return': 'ret'}
_KIND_WORDS = {'external': 'чужая система', 'db': 'запись в хранилище', 'queue': 'очередь', 'throw': 'исключение',
               'drop': 'результат проверки выброшен', 'table': 'таблица, записей'}

_STYLE = '''
:root { --bg:#f6f7f9; --panel:#fff; --fg:#17202b; --muted:#5a6573; --line:#dde2e8; --accent:#1f5fbf; --lane:#f1f4f8;
  --n-entry:#e8f0fc; --n-fn:#f6f7f9; --n-other:#f1f1f1; --n-ext:#eef7ee; --n-data:#e8f0fc; --n-warn:#fff4e0;
  --n-crit:#fdecec; --n-cond:#fff8e1; --n-minor:#f6f6dc;
  --hover:#eef2f7; --sel:#dce7f8; --crit:#c62828; --crit-bg:#fdecec; --warn:#b26a00; --warn-bg:#fff4e0;
  --minor:#6b6f00; --minor-bg:#f6f6dc; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#11161d; --panel:#18202a; --lane:#1f2833; --n-entry:#1d2f4d; --n-fn:#252e3a; --n-other:#262b31; --n-ext:#1b3324; --n-data:#1b2c47; --n-warn:#3d2c10; --n-crit:#45201f; --n-cond:#3a3013; --n-minor:#2e2e14;
  --fg:#e4e9ef; --muted:#9aa6b4; --line:#2a3441; --accent:#6ea4f5; --hover:#212b37; --sel:#1d3352;
  --crit:#ff7b72; --crit-bg:#3a1d1d; --warn:#f0b75a; --warn-bg:#3a2a12; --minor:#d4d47a; --minor-bg:#2c2c16;
  color-scheme: dark; } }
:root[data-theme="dark"] { --bg:#11161d; --panel:#18202a; --lane:#1f2833; --n-entry:#1d2f4d; --n-fn:#252e3a; --n-other:#262b31; --n-ext:#1b3324; --n-data:#1b2c47; --n-warn:#3d2c10; --n-crit:#45201f; --n-cond:#3a3013; --n-minor:#2e2e14; --fg:#e4e9ef; --muted:#9aa6b4; --line:#2a3441;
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
<nav class="tabs" role="tablist" aria-label="Виды схем">{tabs}</nav>
<section id="main-view" class="main-view" role="tabpanel"></section>
<section><h2>Находки</h2><div class="dia"><table><thead><tr><th>Уровень</th><th>Что</th><th>Сценарий</th>
<th>Где</th></tr></thead><tbody>{rows}</tbody></table></div></section>
</main></div>{data}'''
# Вкладки — виды схем для главного блока: (id, подпись). Схему вида строит `_code_map_render_views`.
CODE_MAP_RENDER_TABS = (('content', 'Содержимое'), ('flow', 'Блок-схема'), ('sequence', 'Последовательность'),
                        ('classes', 'Классы'), ('calls', 'Граф вызовов'))

