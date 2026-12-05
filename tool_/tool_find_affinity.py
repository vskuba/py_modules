"""
Связанность областей (namespace) 0–10: насколько вместе работают `ssh_` и `mysql_`, `adb_` и `jira_`.

Нужна при сборке цепочки инструментов: на шаге два похожих кандидата из разных областей —
берётся тот, чья область теснее связана с областями соседних шагов («скриншот телефона»
рядом с `adb_`-шагами уходит в `adb_`, а не в `dsh_board_ask`). Оценки **вычисляются, а
не хранятся**: таблица руками на сотню namespace — это тысячи пар, и устаревает она с
первым новым namespace. Источника два, и каждый сам по себе — свидетельство связи:

* **импорты** — модули области A импортируют область B (`whatsapp_report` → `pdf_`);
* **журнал** `tool_usage` — инструменты двух областей запускались в одной сессии друг за
  другом в пределах окна (`TOOL_FIND_AFFINITY_WINDOW_S`): так видна связь, которой в
  коде нет (`jira_` и `http_` в руках агента).

Оценка пары — большая из двух; своя область с собой — 10. Насыщение: столько связей
(`TOOL_FIND_AFFINITY_IMPORT_FULL` импортов, `TOOL_FIND_AFFINITY_JOURNAL_FULL` переходов)
уже дают 10, дальше счёт не растёт.

    python -m tool_.tool_find_affinity adb_          # соседи области по убыванию
    python -m tool_.tool_find_affinity adb_ jira_    # оценка одной пары с разбором
    python -m tool_.tool_find_affinity               # самые связанные пары слоя

Тот же обход служит и `tool_find_wraps`: какие функции общего слоя обёрнуты модулями
проекта — проектный поиск по шагам выбирает на шаге обёртку, а не обёрнутое.

⚠ Связанность различает **области**, а не инструменты внутри одной: `ssh_put` и `ssh_x`
она не рассудит — у них одни соседи. Это работа поиска по словам и голосования.
⚠ Пустой журнал не ошибка: остаются одни импорты.
"""
import argparse
import ast
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_.tool_catalog import TOOL_CATALOG_ROOT

TOOL_FIND_AFFINITY_MAX = 10
TOOL_FIND_AFFINITY_IMPORT_FULL = 5     # столько строк импорта между областями — полная связь
TOOL_FIND_AFFINITY_JOURNAL_FULL = 5    # столько переходов A↔B в сессиях — полная связь
TOOL_FIND_AFFINITY_WINDOW_S = 600      # переход считается, если запуски не дальше 10 минут


def tool_find_affinity(roots=None, journal=None) -> dict:
    """Посчитать связанность всех пар областей; вернуть {'pairs': {frozenset: оценка}, 'imports', 'journal'}.

    Args:
        roots: корни с namespace-подкаталогами (как `py_modules`); пусто — общий слой.
        journal: события `tool_usage` списком; None — читается журнал по умолчанию,
            `[]` — без журнала (одни импорты).

    Returns:
        dict: `pairs` — оценка 0–10 по паре областей (своя с собой не хранится, см.
        `tool_find_affinity_pair`); `imports` и `journal` — сырые счётчики по парам, для разбора.
    """
    bases = tuple(str(Path(r).resolve()) for r in (roots or [TOOL_CATALOG_ROOT]))
    imports = _imports(bases)
    if journal is None:
        from tool_.tool_usage import tool_usage_load
        journal = tool_usage_load()
    moves = _journal_moves(journal, {one for pair in imports for one in pair})
    pairs = {}
    for pair in set(imports) | set(moves):
        pairs[pair] = max(_scale(imports.get(pair, 0), TOOL_FIND_AFFINITY_IMPORT_FULL),
                          _scale(moves.get(pair, 0), TOOL_FIND_AFFINITY_JOURNAL_FULL))
    return {'pairs': pairs, 'imports': dict(imports), 'journal': dict(moves)}


def tool_find_affinity_pair(a: str, b: str, table: dict) -> int:
    """Оценка пары областей 0–10 из готовой таблицы `tool_find_affinity`; своя область — 10, нет связи — 0."""
    a, b = _norm(a), _norm(b)
    if a == b:
        return TOOL_FIND_AFFINITY_MAX
    return table['pairs'].get(frozenset((a, b)), 0)


def tool_find_affinity_namespace(record: dict) -> str:
    """Область находки `tool_find` (или имени модуля `logs_.logs_x`): первый сегмент пути."""
    where = record.get('where', '') if isinstance(record, dict) else str(record)
    return _norm(where.replace('\\', '/').split('/')[0].split('.')[0])


def tool_find_wraps(roots=None) -> dict:
    """Кто что обёртывает: {(путь общего модуля, имя): путь модуля проекта}.

    Нужна проектному поиску цепочкой: шаг нашёл функцию py_modules, а проект зовёт её
    через свою обёртку — выбирать надо обёртку, а не обёрнутое. Скан — тот же, что у
    импортов связанности (`file_walk` + AST по namespace-каталогам), только смотрит
    импорты **из-за** корня: то, что лежит в самих корнях, проектной обёрткой не считается.

    Args:
        roots: корни проекта с namespace-подкаталогами; пусто — ничего не сканируется.

    Returns:
        dict: ключ — пара (путь общего модуля `a/b.py`, импортированное имя); при
        импорте модуля целиком — имя `*`; обёрткой считается первый импортирующий модуль.
    """
    return _wraps(tuple(str(Path(r).resolve()) for r in roots or []))


# ── приватное ──


def _norm(name: str) -> str:
    return (name or '').strip().lower()


def _resolve(name: str, table: dict) -> str:
    """Имя области из командной строки: `adb` → `adb_`, если такой области нет, а с подчёркиванием есть."""
    name = _norm(name)
    known = {one for pair in table['pairs'] for one in pair}
    return name + '_' if name not in known and name + '_' in known else name


@lru_cache(maxsize=8)
def _imports(bases: tuple) -> Counter:
    """Строки импорта между разными областями всех корней, по парам."""
    from file_.file_walk import file_walk
    known = {p.name for base in bases for p in Path(base).iterdir() if p.is_dir()}
    found = Counter()
    for base in bases:
        for path in file_walk(base, suffixes=('.py',)):
            own = path.relative_to(base).parts[0]
            if own not in known or len(path.relative_to(base).parts) < 2:
                continue
            try:
                tree = ast.parse(path.read_text(encoding='utf-8', errors='replace'))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                for other in _imported(node):
                    if other in known and other != own:
                        found[frozenset((_norm(own), _norm(other)))] += 1
    return found


def _imported(node) -> list:
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return [node.module.split('.')[0]]
    if isinstance(node, ast.Import):
        return [alias.name.split('.')[0] for alias in node.names]
    return []


@lru_cache(maxsize=8)
def _wraps(bases: tuple) -> dict:
    """Рёбра обёрток того же обхода, что `_imports`, но направление — из корня наружу.

    Импорт области, которой в самих корнях нет, — это общий слой, которым пользуется
    модуль корня. Имя после `import` сохраняем: это функция, а если импортируют модуль
    целиком — `*`, обёртка тогда всего модуля. Чужие имена (стандартная библиотека)
    попадают наравне и не мешают: в описи поиска их нет.
    """
    from file_.file_walk import file_walk
    found = {}
    for base in bases:
        known = {p.name for p in Path(base).iterdir() if p.is_dir()}
        for path in sorted(file_walk(base, suffixes=('.py',))):
            rel = path.relative_to(base)
            if len(rel.parts) < 2 or rel.parts[0] not in known:
                continue
            try:
                tree = ast.parse(path.read_text(encoding='utf-8', errors='replace'))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                for mod, name in _wrap_edges(node):
                    if mod.split('/')[0] not in known:  # из-за корня — общий слой
                        found.setdefault((mod, name), rel.as_posix())
    return found


def _wrap_edges(node) -> list:
    """Рёбра обёртки с узла импорта: `(путь модуля, имя)`; имя `*` — модуль целиком."""
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        if '.' in node.module:  # from a.b import f — f живут в a/b.py
            return [(node.module.replace('.', '/') + '.py', alias.name) for alias in node.names]
        # from a import b — b либо модуль a/b.py, либо имя из пакета a: проверять здесь нечем,
        # ключ с `*` поймает первую форму, а вторая просто никогда не совпадёт с находкой.
        return [(f"{node.module}/{alias.name}.py", '*') for alias in node.names]
    if isinstance(node, ast.Import):
        return [(alias.name.replace('.', '/') + '.py', '*') for alias in node.names]
    return []


def _journal_moves(events: list, known: set) -> Counter:
    """Переходы между областями: соседние запуски одной сессии в пределах окна.

    Область из журнала берётся, если она известна по импортам или названа по правилу
    слоя — с хвостовым `_` (`logs_` проекта); прочее (`src.x` — префикс пути) пропускается.
    """
    last = {}
    moves = Counter()
    for event in sorted(events, key=lambda e: e.get('t', 0)):
        name = event.get('name') or ''
        here = _norm(name.split('.')[0])
        if event.get('kind') != 'run' or '.' not in name or not (here in known or here.endswith('_')):
            continue
        session = event.get('session') or event.get('project') or ''
        prev = last.get(session)
        if prev and prev[0] != here and event.get('t', 0) - prev[1] <= TOOL_FIND_AFFINITY_WINDOW_S:
            moves[frozenset((prev[0], here))] += 1
        last[session] = (here, event.get('t', 0))
    return moves


def _scale(count: int, full: int) -> int:
    return round(TOOL_FIND_AFFINITY_MAX * min(1.0, count / full))


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m tool_.tool_find_affinity',
                                 description='Связанность областей (namespace) 0–10 из импортов и журнала запусков')
    ap.add_argument('names', nargs='*', help='одна область — её соседи; две — оценка пары')
    ap.add_argument('--root', action='append', default=None, help='корень с namespace-ами (повторяемо)')
    ap.add_argument('--no-journal', action='store_true', help='только импорты')
    ap.add_argument('--limit', type=int, default=20)
    ns = ap.parse_args(argv)
    roots = (ns.root or []) + [TOOL_CATALOG_ROOT] if ns.root else None
    table = tool_find_affinity(roots, [] if ns.no_journal else None)
    if len(ns.names) == 2:
        a, b = (_resolve(x, table) for x in ns.names)
        pair = frozenset((a, b))
        print(f'{a} ↔ {b}: {tool_find_affinity_pair(a, b, table)}/10'
              f'  (импортов {table["imports"].get(pair, 0)}, переходов в журнале {table["journal"].get(pair, 0)})')
        return 0
    rows = sorted(table['pairs'].items(), key=lambda kv: -kv[1])
    if ns.names:
        me = _resolve(ns.names[0], table)
        rows = [(p, s) for p, s in rows if me in p]
    for pair, score in rows[:ns.limit]:
        a, b = sorted(pair)
        print(f'{score:>2}/10  {a} ↔ {b}  (импортов {table["imports"].get(pair, 0)},'
              f' переходов {table["journal"].get(pair, 0)})')
    return 0


if __name__ == '__main__':
    sys.exit(_main())
