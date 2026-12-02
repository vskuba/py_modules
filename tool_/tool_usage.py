"""
Статистика инструментов: что и как часто запускают, чем кончается поиск, и почему инструмента не видно.

Два вопроса, на которые раньше было нечем ответить: какие инструменты зовут чаще всех и какие не
зовут никогда; и — если не зовут — **почему**. Причин три, и лечатся они по-разному:

* `unfindable` — поиск не отдаёт инструмент даже по его собственному описанию: дефект в описи или
  докстринге, чинить код;
* `shown_not_run` — поиск его показывал, но никто не запустил: описание вводит в заблуждение
  либо инструмент не нужен;
* `never_surfaced` — ни запусков, ни показов: просто редкая задача.

Журнал — дописываемый JSONL `~/.cache/tool_usage/usage.jsonl` (0600; `TOOL_USAGE_FILE` меняет
путь, `TOOL_USAGE_OFF=1` выключает). Пишутся только имена модулей, коды возврата, секунды и слова
поискового запроса; **аргументы запусков не пишутся** — в них бывают ключи. Запись не бросает:
журнал не должен ломать инструмент. Проект поиска вешает запись в `ToolFindProject.search`, запуск —
обёртка проекта (`bin/cai`).

    python -m tool_.tool_usage --days 30 --project cai          # сводка из журнала
    python -m tool_.tool_usage --project tool_find               # поиски прямым `tool_find`
    python -m tool_.tool_usage --probe-catalog                   # находимость функций общего слоя
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

TOOL_USAGE_FILE = Path.home() / '.cache' / 'tool_usage' / 'usage.jsonl'
# Запуск в пределах этого окна после поиска считается его исходом: поиск «сработал».
TOOL_USAGE_WINDOW_MIN = 10
# Сколько первых находок поиска помнить: человек читает верх выдачи.
TOOL_USAGE_HITS = 5
# Сколько топ-находок смотреть в пробе: тот же потолок, что у выдачи поиска.
TOOL_USAGE_PROBE_LIMIT = 8
# Коды «рабочего отказа»: инструмент ответил «нет» (не найдено, публиковать нельзя) или не понял
# аргументы. Всё прочее ненулевое — падение: 70 (`tool_run`, необработанное исключение), сигналы.
TOOL_USAGE_DECLINE_RC = (1, 2)


def tool_usage_key(hit: dict) -> str:
    """Ключ инструмента из находки поиска: `package.module`; пусто — находка не про модуль."""
    if hit.get('module'):
        return str(hit['module'])
    where = str(hit.get('where') or '')
    if not where.endswith('.py'):
        return ''
    return where[:-3].replace('/', '.')


def tool_usage_func_key(hit: dict) -> str:
    """Ключ функции из находки: `package.module:function`; пусто — находка не про функцию модуля."""
    module = tool_usage_key(hit)
    return f'{module}:{hit.get("name")}' if module and hit.get('name') else ''


def tool_usage_catalog_probe(root=None, limit: int = TOOL_USAGE_PROBE_LIMIT) -> dict:
    """
    Проба находимости функций общего слоя: каждую публичную функцию ищут первой строкой её докстринга.

    Тесты, приватные функции, функции без описания, `main` и сам `tool_find` (он исключает себя
    из выдачи намеренно) не участвуют. Ранг 0 у низкоуровневой функции за фасадом (`dsh_session_*`
    за `dsh_board_*`) — обычно правильная выдача, а не дефект: смотри, кто стоит сверху. Около 0.15 с на функцию —
    полторы тысячи функций это минуты; запросы пробы в журнал не пишутся.

    Args:
        root: корень описи; пусто — сам `py_modules`.

    Returns:
        `{'package.module:function': ранг | 0}`.
    """
    from tool_.tool_catalog import TOOL_CATALOG_ROOT, tool_catalog
    from tool_.tool_find import TOOL_FIND_SELF, tool_find
    base = root or TOOL_CATALOG_ROOT
    inventory = [{'module': f'{r["where"][:-3].replace("/", ".")}:{r["name"]}', 'summary': r.get('summary', '')}
                 for r in tool_catalog(base)
                 if r.get('kind') == 'func' and r.get('summary') and not r['name'].startswith(('_', 'test_'))
                 and not r['where'].endswith('_test.py')
                 # `main` — вход CLI, не инструмент; сам поиск себя из выдачи исключает намеренно
                 and r['name'] != 'main' and r['where'] != TOOL_FIND_SELF]
    return tool_usage_probe(inventory, lambda q, n: tool_find(q, limit=n, root=base, roots=[]),
                            limit, key=tool_usage_func_key)


def tool_usage_log(kind: str, project: str, path: str = '', **fields) -> bool:
    """
    Дописать событие в журнал; никогда не бросает.

    Args:
        kind: `find` (поиск: `query`, `hits`, `n`, `best` — лучшее покрытие слов запроса, `weak` —
            ниже порога доверия поиска) или `run` (запуск: `name`, `rc`, `sec`).
        project: чей журнал (`cai`); по нему статистика фильтрует.
        path: файл журнала; пусто — `TOOL_USAGE_FILE` из окружения или умолчание.

    Returns:
        True — записано; False — выключено (`TOOL_USAGE_OFF`, либо идёт pytest без явного пути)
        или записать не вышло.
    """
    if os.environ.get('TOOL_USAGE_OFF') == '1':
        return False
    if not path and 'PYTEST_CURRENT_TEST' in os.environ and not os.environ.get('TOOL_USAGE_FILE'):
        return False  # тесты не пишут в настоящий журнал: явный `path` или TOOL_USAGE_FILE — можно
    try:
        target = Path(path or os.environ.get('TOOL_USAGE_FILE') or TOOL_USAGE_FILE)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Номер сессии Claude Code, из которой запуск, — его кладёт в окружение команд сам
        # Claude Code; по нему таблица сессий считает инструменты сессии (`tool_usage_session`).
        session = os.environ.get('CLAUDE_CODE_SESSION_ID') or ''
        line = json.dumps({'t': int(time.time()), 'kind': kind, 'project': project,
                           **({'session': session} if session else {}), **fields}, ensure_ascii=False)
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as out:
            out.write(line + '\n')
        return True
    except (OSError, TypeError, ValueError):
        return False


def tool_usage_load(path: str = '', days: int = 0, project: str = '') -> list:
    """События журнала по порядку; битые строки пропускаются, `days`/`project` — фильтры."""
    target = Path(path or os.environ.get('TOOL_USAGE_FILE') or TOOL_USAGE_FILE)
    if not target.is_file():
        return []
    since = time.time() - days * 86400 if days else 0
    events = []
    for line in target.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (isinstance(event, dict) and event.get('t', 0) >= since
                and (not project or event.get('project') == project)):
            events.append(event)
    return sorted(events, key=lambda e: e.get('t', 0))


def tool_usage_probe(inventory: list, search, limit: int = TOOL_USAGE_PROBE_LIMIT, key=None) -> dict:
    """
    Находится ли каждый инструмент по собственному описанию: дефект поиска, а не редкость.

    Args:
        inventory: `[{'module': 'pkg.mod', 'summary': '…'}]` — что проект умеет.
        search: `search(query, limit) -> [hit]` — поиск проекта (`ToolFindProject.search`).
        limit: сколько верхних находок считается «нашёлся».
        key: находка → ключ, сравниваемый с `module` описи; пусто — `tool_usage_key` (модуль).
            Для пробы по функциям — `tool_usage_func_key`.

    Returns:
        `{module: ранг (с 1) | 0}` — 0: в верхних `limit` его нет. Инструмент без описания
        получает 0: искать его нечем, и это тоже дефект.
    """
    ranks, was = {}, os.environ.get('TOOL_USAGE_OFF')
    os.environ['TOOL_USAGE_OFF'] = '1'  # запросы пробы — не поиски людей: в журнал не идут
    try:
        for tool in inventory:
            summary = str(tool.get('summary') or '').strip()
            rank = 0
            if summary:
                keys = _tool_usage_unique((key or tool_usage_key)(hit) for hit in search(summary, limit))[:limit]
                rank = keys.index(tool['module']) + 1 if tool['module'] in keys else 0
            ranks[tool['module']] = rank
    finally:
        if was is None:
            os.environ.pop('TOOL_USAGE_OFF', None)
        else:
            os.environ['TOOL_USAGE_OFF'] = was
    return ranks


def _tool_usage_unique(keys) -> list:
    """Ключи без повторов и пустых, порядок первых вхождений: у модуля бывает несколько функций-находок."""
    return list(dict.fromkeys(key for key in keys if key))


def tool_usage_stats(events: list, inventory: list | None = None, probe: dict | None = None,
                     window_min: int = TOOL_USAGE_WINDOW_MIN) -> dict:
    """
    Свести журнал: частоты запусков, исход поисков, диагноз каждому нетронутому инструменту.

    Args:
        events: события `tool_usage_load`.
        inventory: `[{'module', 'summary'}]` — все инструменты проекта; без него «нетронутых» нет.
        probe: результат `tool_usage_probe`; без него `unfindable` не определяется.

    Returns:
        `{'finds': {'total','zero','weak','followed'}, 'runs': [(модуль, число)],
        'failed': [(модуль, число)] — падения (rc вне 0/1/2), 'declined': [(модуль, число)] — рабочие
        отказы (rc 1/2), 'shown': {модуль: число}, 'idle': {диагноз: [модули]}, 'misses': [запрос, …],
        'weak': [запрос, …] — под запрос инструмента нет или он плохо описан}` —
        `followed`: после поиска в окне запущен один из его верхних результатов; `misses` — запросы
        без находок или без последующего запуска (материал для правки описаний).
    """
    runs, failed, declined, shown = Counter(), Counter(), Counter(), Counter()
    finds = {'total': 0, 'zero': 0, 'weak': 0, 'followed': 0}
    misses, weak = [], []
    runs_at = [(e['t'], e.get('name', '')) for e in events if e.get('kind') == 'run']
    for event in events:
        if event.get('kind') == 'run':
            runs[event.get('name', '')] += 1
            rc = event.get('rc', 0)
            if rc in TOOL_USAGE_DECLINE_RC:
                declined[event.get('name', '')] += 1
            elif rc != 0:
                failed[event.get('name', '')] += 1
        elif event.get('kind') == 'find':
            hits = list(event.get('hits') or [])
            finds['total'] += 1
            shown.update(hits)
            if event.get('weak'):
                finds['weak'] += 1
                weak.append(event.get('query', ''))
            if not hits:
                finds['zero'] += 1
                misses.append(event.get('query', ''))
            elif any(t >= event['t'] and t - event['t'] <= window_min * 60 and name in hits
                     for t, name in runs_at):
                finds['followed'] += 1
            else:
                misses.append(event.get('query', ''))
    idle = {'unfindable': [], 'shown_not_run': [], 'never_surfaced': []}
    for tool in inventory or []:
        module = tool['module']
        if runs[module]:
            continue
        if probe is not None and probe.get(module, 1) == 0:
            idle['unfindable'].append(module)
        elif shown[module]:
            idle['shown_not_run'].append(module)
        else:
            idle['never_surfaced'].append(module)
    return {'finds': finds, 'runs': runs.most_common(), 'failed': failed.most_common(),
            'declined': declined.most_common(), 'shown': dict(shown), 'idle': idle,
            'misses': misses, 'weak': weak}


def tool_usage_format(stats: dict, top: int = 10, total_tools: int = 0) -> str:
    """Сводка словами: самые частые, нетронутые по причинам, исход поисков, запросы без исхода."""
    finds, lines = stats['finds'], []
    rate = f'{100 * finds["followed"] // finds["total"]}%' if finds['total'] else '—'
    lines.append(f'Поиск: {finds["total"]} запросов, слабых {finds.get("weak", 0)} (инструмента нет или он '
                 f'плохо описан), закончились запуском найденного {finds["followed"]} ({rate})')
    lines.append(f'Запусков: {sum(n for _, n in stats["runs"])}, разных инструментов {len(stats["runs"])}'
                 + (f' из {total_tools}' if total_tools else ''))
    lines += ['', f'Чаще всего ({top}):'] + [f'  {n:>5}  {name}' for name, n in stats['runs'][:top]]
    if stats['failed']:
        lines += ['', 'Падают (трейсбек или сигнал — дефект):'] + [f'  {n:>5}  {name}' for name, n in stats['failed'][:top]]
    if stats.get('declined'):
        lines += ['', 'Отвечают «нет» (rc 1/2 — рабочий отказ, не сбой):'] + [
            f'  {n:>5}  {name}' for name, n in stats['declined'][:top]]
    notes = {'unfindable': 'не находятся даже по своему описанию — чинить опись/докстринг',
             'shown_not_run': 'поиск показывал, никто не запустил — описание или ненужность',
             'never_surfaced': 'ни запусков, ни показов — редкая задача'}
    for key, text in notes.items():
        names = stats['idle'][key]
        if names:
            lines += ['', f'{len(names)} {text}:'] + [f'  {name}' for name in names]
    if stats.get('weak'):
        lines += ['', 'Слабые запросы — инструмента нет или описание не теми словами:'] + [
            f'  «{q}»' for q in list(dict.fromkeys(stats['weak']))[-10:]]
    if stats['misses']:
        lines += ['', 'Запросы без исхода (последние):'] + [
            f'  «{q}»' for q in list(dict.fromkeys(stats['misses']))[-10:]]
    return '\n'.join(lines)


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='tool_usage', description=__doc__.split('\n')[1])
    ap.add_argument('--days', type=int, default=0, help='за сколько дней; 0 — за всё время')
    ap.add_argument('--project', default='', help='чей журнал (cai)')
    ap.add_argument('--file', default='')
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--probe-catalog', action='store_true',
                    help='проба находимости всех функций общего слоя (минуты)')
    a = ap.parse_args(argv)
    if a.probe_catalog:
        ranks = tool_usage_catalog_probe()
        lost = sorted(name for name, rank in ranks.items() if rank == 0)
        spread = Counter(ranks.values())
        print(f'функций: {len(ranks)}; первыми: {spread[1]}; в верхних {TOOL_USAGE_PROBE_LIMIT}: '
              f'{len(ranks) - len(lost)}; не находятся по своему описанию: {len(lost)}')
        print('\n'.join(f'  {name}' for name in lost))
        return 1 if lost else 0
    events = tool_usage_load(a.file, a.days, a.project)
    print(tool_usage_format(tool_usage_stats(events), a.top) if events else 'журнал пуст')
    return 0


if __name__ == '__main__':
    sys.exit(_main())
