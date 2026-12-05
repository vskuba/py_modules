"""
Найти инструмент по намерению: «хочу залогиниться» → чем это здесь делают.

Функций в общем слое больше четырёх сотен, общего реестра нет, и второй вариант уже
существующей функции пишется обычно не от лени — оттого, что первую не нашли. Вход сюда
один: сказать словами, что нужно, и получить короткий список кандидатов с путём и первой
строкой докстринга.

Поиск **лексический**, без эмбеддингов и без индекса на диске: опись собирается обходом
дерева за пару секунд (`tool_catalog`), а слова запроса сводятся со словами описи по
общему куску — так «логин» находит «автоперелогин», а «кадр» — «кадры». Голую лексику
догоняют три доводки: снятие русских окончаний («вкладку» и «вкладки» — одно слово),
синонимная таблица `tool_find_synonyms.txt` («зависшая» ↔ «не отвечает», «chrome» ↔
`browser`) и строка докстринга «Ищут словами: …» — как задачу формулируют живыми
словами; она индексируется под самым большим весом. Клавиша `ё` не условие поиска:
в корпусе и в запросе она сворачивается в `е` — «отчёт» и «отчета» одно слово и без
окончаний. Когда запрос покрыт слабо и
доводки не помогли, вместо выдуманной выдачи печатается карта — namespace'ы и темы
документации, по которым видно, куда идти дальше.

Многошаговый запрос («…, потом …») CLI отвечает цепочкой шагов, как `tool_find_steps`:
каждый шаг ищется своим запросом, а не одним мешком слов; `--flat` — один ранжированный
список, как было до цепочек. `tool_find()` из кода остаётся списком: цепочка — свойство
входа, а не ранжировщика.

Функций из `*_test.py` и с именем `test_*` в выдаче нет: заголовок теста описывает
проверку, а не инструмент. Совпал тест — его вес передаётся функциям проверяемого
модуля (`--tests` возвращает тесты в выдачу как есть).

Ищем по нескольким слоям: кроме самого `py_modules` — корни проекта (`--root DIR`
повторяемо или `TOOL_FIND_ROOTS` через `os.pathsep`). Корень — каталог, чьи подкаталоги
— namespace-ы (как сам `py_modules`: `ci_/` с файлами `ci_*.py`); опись каждого корня
собирает тот же `tool_catalog`, отдельного сканера нет. Ни `--root`, ни переменной —
корень берётся сам: `src/` git toplevel-а от текущего каталога, если в нём есть
каталоги вида `dashboard_/`; обычный вызов из проекта видит свои инструменты без
наводящих аргументов. Первой строкой печати — перечисление корней, которые реально
прошли поиск (`Корни поиска: [cashier-service-ai/src], [py_modules]`): слепоту на
проектный слой видно сразу. Находки помечены меткой корня
(`[cashier-service-ai/src]`) и строкой запуска (`python -m <ns>.<module>`, а при
`<root>/../bin/cai` — `bin/cai <module>`). Отсутствие или пустота **заданного** корня —
не ошибка: он пропускается одной строкой предупреждения; авто-поиск молчит, когда
git или namespace-ов в нём нет.
"""
import os
import re
import sys

from functools import lru_cache
from pathlib import Path

# Файл запускают и путём (`python3 py_modules/tool_/tool_find.py`). Тогда первым в путях
# лежит каталог файла, и `import tool_` находит соседний модуль вместо пакета.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_.tool_catalog import TOOL_CATALOG_ROOT, tool_catalog, tool_catalog_cli_mark

TOOL_FIND_LIMIT = 12
TOOL_FIND_ROOTS_ENV = 'TOOL_FIND_ROOTS'  # дополнительные корни, os.pathsep
TOOL_FIND_MIN_STEM = 5          # общий кусок, с которого слова считаются роднёй
TOOL_FIND_MIN_ROOT = 4          # корень, остающийся после снятия окончания
TOOL_FIND_PREFIX = 0.85         # общее начало: «картинка» и «картинке» — одно слово
TOOL_FIND_FRAGMENT = 0.45       # кусок в середине: «логин» внутри «залогиниться» — может, случайность
TOOL_FIND_WEAK = 0.5            # качество совпадения, ниже которого выдача признаётся слабой
TOOL_FIND_SYNONYM = 0.9         # совпадение словом из синонимной группы — чуть дешевле точного
TOOL_FIND_TEST_BOOST = 0.5      # доля веса находки-теста, передаваемая функциям её модуля
TOOL_FIND_SYNONYMS_FILE = Path(__file__).resolve().parent / 'tool_find_synonyms.txt'

# Себя инструмент из выдачи убирает: «ищи инструмент искалкой инструментов» — не ответ,
# а слова примеров из его докстрингов иначе становятся корпусом и ловят чужие запросы.
TOOL_FIND_SELF = 'tool_/tool_find.py'
TOOL_FIND_WEIGHT = {'name': 5.0, 'summary': 3.0, 'where': 3.0, 'text': 1.0, 'search': 8.0}
TOOL_FIND_SPLIT = re.compile(r'[^0-9a-zа-яё]+')

# Русские окончания, снимаемые перед сравнением слов — только те, за которыми
# корень остаётся не короче `TOOL_FIND_MIN_ROOT`; порядок: от длинных к коротким.
# Чередования корней («закрыть»/«закрывается») окончаний не боятся — для них
# синонимная таблица.
TOOL_FIND_ENDINGS = tuple(sorted((
    'ивать', 'ывать', 'овать', 'евать', 'аться', 'яться',
    'ывали', 'ивали', 'овали', 'ывала', 'ивала', 'овала', 'ывало', 'ивало', 'овало',
    'ются', 'ется', 'ятся', 'аются', 'ались', 'ание', 'ение', 'ние',
    'ться', 'тся', 'ься', 'ала', 'яла', 'ало', 'яло', 'али', 'яли', 'ила', 'ыло',
    'ули', 'или', 'ает', 'яет', 'ует', 'иет', 'ают', 'яют', 'уют', 'ешь', 'ишь',
    'ёт', 'уем', 'им', 'ите', 'ими', 'ями', 'ами', 'ыми', 'ого', 'его', 'ому', 'ему',
    'ых', 'их', 'ах', 'ях', 'ам', 'ям', 'ия', 'ья', 'ию', 'ью', 'ов', 'ев', 'ий',
    'ый', 'ие', 'ые', 'ая', 'яя', 'ую', 'юю', 'ой', 'ей', 'ать', 'ять', 'ть', 'ти',
    'чь', 'ся', 'ла', 'ло', 'ли', 'ет', 'ут', 'ют', 'ат', 'ят', 'ит', 'а', 'я', 'ы',
    'и', 'о', 'е', 'у', 'ю', 'ь',
), key=len, reverse=True))
TOOL_FIND_CYRILLIC = re.compile(r'[а-яё]')

# Слова, которыми описывают намерение, а не предмет: в описи они не значат ничего.
TOOL_FIND_STOP = frozenset((
    'как', 'что', 'чем', 'где', 'для', 'это', 'или', 'без', 'над', 'под', 'при',
    'хочу', 'нужно', 'надо', 'мне', 'сделать', 'получить', 'py', 'the', 'and',
))

_ROOTS_SCAN: dict[str, list[dict]] = {}  # опись корня один раз за процесс — см. `_scan`


def tool_find(query: str, limit: int = TOOL_FIND_LIMIT, root=None,
              roots=None, tests: bool = False) -> list[dict]:
    """Найти инструмент по намерению, сказанному словами.

    Args:
        query: что нужно сделать — «снять экран телефона», «залогиниться в панель».
        limit: сколько кандидатов вернуть.
        root: корень py_modules; пусто — тот, где лежит этот файл.
        roots: дополнительные корни проекта (каталоги, чьи подкаталоги — namespace-ы);
            читаются и из `TOOL_FIND_ROOTS`, параметр их дополняет, а не заменяет.
            Ни здесь, ни в переменной — авто-поиск: `src/` git toplevel-а от cwd,
            если в нём есть каталоги вида `dashboard_/`.
        tests: держать ли в выдаче функции из `*_test.py` и `test_*`; по умолчанию нет —
            их вес вместо этого передаётся функциям проверяемого модуля.

    Returns:
        list[dict]: записи описи (см. `tool_catalog`) с добавленными `score`,
        `coverage` и `weight` = `score × coverage` — он и есть ключ порядка, его
        печатает CLI. Пусто — не нашлось ничего.
        При нескольких корнях у записи появляется `root` (метка корня), а у функций
        чужого корня — `run` (строка запуска); при одном общем слое записей нет —
        выдача ровно как без этой возможности.

    ⚠ `coverage` важнее `score` и считается **по качеству**, а не по числу слов:
    точное совпадение или та же словоформа после снятия окончания дают 1.0, общее
    начало — `TOOL_FIND_PREFIX`, кусок в середине слова — всего `TOOL_FIND_FRAGMENT`.
    Слово-синоним из таблицы засчитывается в покрытие с множителем
    `TOOL_FIND_SYNONYM` — предупреждение о слабом покрытии остаётся честным и с
    доводкой. Поэтому запрос, совпавший одним обрывком, честно проваливается ниже
    `TOOL_FIND_WEAK`, и CLI печатает карту вместо выдуманной выдачи.

    ⚠ Совпадение лексическое с доводкой: окончания снимаются, слова группы из
    `tool_find_synonyms.txt` зовутся на помощь, когда точное родство не вышло.
    Синоним, которого нет в таблице («залогиниться» и «вошедший клиент»), встретит
    только карта.

    ⚠ Оценивание общее для всех корней: при равном весе находка проектного корня
    идёт выше находки общего слоя — порядком roots (сначала проектные, слой последний).
    """
    bases, skipped = _roots(roots, root)
    _warn_roots(skipped)

    wanted = _tokens(query)
    if not wanted:
        return []

    records: list[dict] = []
    rank_of: list[int] = []
    for rank, base in enumerate(bases):
        for record in base['records']:
            if record['where'] == TOOL_FIND_SELF:
                continue
            record = dict(record)  # опись корня кэшируется — правки только в копии
            if not base['default'] or len(bases) > 1:
                record['root'] = base['tag']
                if record['kind'] == 'func' and not base['default']:
                    record['run'] = _run(base['base'], record['where'])
            records.append(record)
            rank_of.append(rank)

    vocab: dict[str, dict[int, float]] = {}

    for index, record in enumerate(records):
        for field, weight in TOOL_FIND_WEIGHT.items():
            for token in set(_tokens(str(record.get(field, '')))):
                owners = vocab.setdefault(token, {})
                if owners.get(index, 0.0) < weight:
                    owners[index] = weight

    score: dict[int, float] = {}
    covered: dict[int, dict] = {}
    stems = {token: _stem(token) for token in vocab}

    for want in set(wanted):
        variants = None  # слова синонимной группы; зовутся, только если прямое родство не вышло
        for token, owners in vocab.items():
            kin = _kinship(want, token, stems[token])
            if not kin:
                if variants is None:
                    variants = _expand(want)
                for word in variants:
                    kin = _kinship(word, token, stems[token]) * TOOL_FIND_SYNONYM
                    if kin:
                        break
            if not kin:
                continue
            for index, weight in owners.items():
                score[index] = score.get(index, 0.0) + weight * kin
                best = covered.setdefault(index, {})
                if best.get(want, 0.0) < kin:
                    best[want] = kin

    if not tests:
        _drop_tests(records, rank_of, score, covered)

    unique = len(set(wanted))
    coverage = {i: sum(best.values()) / unique for i, best in covered.items()}

    # Вес умножается на покрытие, а не складывается с ним. Иначе одно слово,
    # попавшее в имя функции (вес 5), перевешивает три слова, попавшие в описание
    # темы, — и лучший ответ уезжает вниз, что и случилось на «разовый запрос к базе».
    ranked = sorted(score, key=lambda i: (-score[i] * coverage[i], rank_of[i],
                                          records[i]['where']))

    out = []
    for index in ranked[:limit]:
        record = dict(records[index])
        record['score'] = round(score[index], 2)
        record['coverage'] = round(coverage[index], 2)
        # `weight` — тот самый ключ порядка; печатается то же число, по чему сортировка:
        # «67% третьей после 64%» агент читает как сломанную выдачу.
        record['weight'] = round(score[index] * coverage[index], 2)
        out.append(record)

    return out


def tool_find_map(root=None, roots=None, warn: bool = True) -> dict:
    """Карта библиотеки — куда идти, когда поиск словами не помог.

    Args:
        root: корень py_modules; пусто — тот, где лежит этот файл.
        roots: дополнительные корни проекта; читаются и из `TOOL_FIND_ROOTS`.
        warn: печатать ли строку пропущенных корней (гасят, когда предупреждение
            уже показал предшествующий вызов того же запуска).

    Returns:
        dict: `roots` — список `{tag, namespaces}` по каждому найденному корню, где
        `namespaces` — `(namespace, сколько функций, сколько с CLI)` по убыванию
        размера; `namespaces` — то же для первого корня (совместимость);
        `topics` — список `(тема, о чём она)` из индекса документации.
    """
    bases, skipped = _roots(roots, root)
    if warn:
        _warn_roots(skipped)

    charts = [{'tag': base['tag'], 'namespaces': _namespaces(base['records'])}
              for base in bases]
    topics = [(r['name'], r['summary']) for base in bases for r in base['records']
              if r['kind'] == 'topic']

    return {'roots': charts,
            'namespaces': charts[0]['namespaces'] if charts else [],
            'topics': topics}


def main(argv: list[str] | None = None) -> None:
    """CLI: `python -m tool_.tool_find «намерение» [--limit N] [--root DIR] [--map] [--tests] [--flat]`.

    Многошаговый запрос («…, потом …», «…; …») отвечает цепочкой шагов, как
    `tool_find_steps`: каждый шаг ищется своим запросом, слова соседних шагов его не
    топят. `--flat` — один ранжированный список, как было до цепочек.
    """
    import argparse

    ap = argparse.ArgumentParser(
        description='Найти инструмент по намерению, сказанному словами: общий слой '
                    'py_modules и корни инструментов проекта.')
    ap.add_argument('query', nargs='*', help='что нужно сделать, обычными словами')
    ap.add_argument('--limit', type=int, default=TOOL_FIND_LIMIT,
                    help='сколько кандидатов показать (в плоском списке)')
    ap.add_argument('--root', action='append', default=[], metavar='DIR',
                    help='каталог проекта, чьи подкаталоги — namespace-ы (`src`); '
                         'повторяемо; ещё корни читаются из TOOL_FIND_ROOTS')
    ap.add_argument('--map', action='store_true',
                    help='не искать, а показать карту namespace по каждому корню и тем')
    ap.add_argument('--tests', action='store_true',
                    help='держать в выдаче функции из `*_test.py` и `test_*`,'
                         ' по умолчанию их нет, а вес их находки уходит функциям модуля')
    ap.add_argument('--flat', action='store_true',
                    help='ответить один ранжированный список, не резать запрос на шаги')
    ns = ap.parse_args(argv)

    if ns.map or not ns.query:
        print(tool_find_map_text(tool_find_map(roots=ns.root)))
        return

    query = ' '.join(ns.query)
    print(_roots_line(_roots(ns.root)[0]))  # что реально ищем — слепоту видно сразу

    if not ns.flat:
        chain = _steps_answer(query, ns.root, ns.tests)
        if chain is not None:
            print()
            print(chain)
            return

    found = tool_find(query, limit=ns.limit, roots=ns.root, tests=ns.tests)
    best = max((f['coverage'] for f in found), default=0.0)
    _log(query, found)

    if found:
        print()
        print(tool_find_text(found))

    if best < TOOL_FIND_WEAK:
        print(f'\n⚠ Запрос «{query}» покрыт слабо'
              f' (качество совпадений {best:.0%}) — выдаче выше верить не стоит:'
              ' слова совпали обрывками, а не целиком.')
        print('  Возьмите namespace или тему с карты ниже и спросите ещё раз'
              ' теми словами, которыми описан модуль.\n')
        print(tool_find_map_text(tool_find_map(roots=ns.root, warn=False)))


def _log(query: str, found: list[dict]) -> None:
    """Прямой поиск — в журнал статистики `tool_usage` (проект `tool_find`); запись не бросает."""
    from tool_.tool_usage import TOOL_USAGE_HITS, tool_usage_key, tool_usage_log
    keys = list(dict.fromkeys(k for k in (tool_usage_key(f) for f in found) if k))[:TOOL_USAGE_HITS]
    best = max((f.get('coverage', 0.0) for f in found), default=0.0)
    tool_usage_log('find', 'tool_find', query=query, hits=keys, n=len(found),
                   best=round(best, 2), weak=best < TOOL_FIND_WEAK, repo=Path.cwd().name)


def _steps_answer(query: str, roots, tests: bool) -> str | None:
    """Выдача цепочкой для многошагового запроса; None, если шаг один — тогда плоский список.

    Тот же закон, что у проектного входа (`tool_find_project`), — чтобы агент, зовущий
    просто `tool_find`, не получал мешок слов там, где один шаг тонит другой. Журнал —
    по событию на шаг: единым запросом цепочка не искалась, а единой записью выглядела
    бы неудачным поиском.

    ⚠ Импорт внутри функции: `tool_find_steps` импортирует `tool_find` на верхнем
    уровне, встречный импорт на верхнем уровне был бы циклом.
    """
    from tool_.tool_find_steps import tool_find_steps, tool_find_steps_split, tool_find_steps_text

    def search(text: str, limit: int) -> list[dict]:
        return tool_find(text, limit=limit, roots=roots, tests=tests)

    if len(tool_find_steps_split(query, search=search)) < 2:
        return None

    result = tool_find_steps(query, roots=roots, search=search)
    for step in result['steps']:
        _log(step['text'], step['found'])
    return tool_find_steps_text(result) + '\n\n' + (
        'Одним ранжированным списком — `--flat`; там слова соседних шагов '
        'смешивают ранжирование.')


def tool_find_text(found: list[dict]) -> str:
    """Выдача одним ранжированным списком — тем же текстом, которым её печатает CLI.

    Args:
        found: находки `tool_find()`; пустой список — пустая строка.

    Returns:
        str: блок без ведущей пустой строки: попадание, при необходимости строка
        запуска и опись. Текст, а не печать, потому что проектный поиск
        (`tool_find_project`) ставит поверх делегированного вывода свои находки и
        отдаёт выдачу целиком — печатающую половину общего слоя он повторяет, а не
        переписывает.

    ⚠ Функции и темы намеренно в одном списке: раздел ломает порядок, и тема,
    покрывшая запрос на 95%, оказывается ниже функций с 33%.
    """
    lines = []

    for item in found:
        if item['kind'] == 'func':
            head = f"🔧 {item['where']}:{item['name']}"
            head += tool_catalog_cli_mark(item)
        else:
            head = f"📄 {item['where']}"

        head += f"  [{item['root']}]" if 'root' in item else ''

        lines.append(f"  {head}  (вес {item['weight']:.1f})")
        if item.get('run'):
            lines.append(f"      запуск: {item['run']}")
        if item['summary']:
            lines.append(f"      {item['summary']}")

    return '\n'.join(lines)


def tool_find_map_text(chart: dict) -> str:
    """Карта тем же текстом, что печатает CLI: namespace по каждому корню и темы."""
    parts = chart.get('roots') or [{'tag': '', 'namespaces': chart.get('namespaces', [])}]
    multi = len(parts) > 1

    lines = []

    for part in parts:
        title = '📦 NAMESPACE (функций / из них исполняет CLI)'
        lines.append(f'{title} — [{part["tag"]}]' if multi else title)
        for space, total, cli in part['namespaces']:
            lines.append(f'  {space:<22} {total:>3} / {cli}')
        if multi:
            lines.append('')

    if not multi:
        lines.append('')  # пустая строка перед темами — раньше её носил префикс '\n'

    lines.append('📄 ТЕМЫ')
    for name, about in chart['topics']:
        lines.append(f'  {name:<22} {about[:96]}')

    return '\n'.join(lines)


def _roots(extra=None, root=None) -> tuple[list[dict], list[str]]:
    """Корни поиска: проектные вперёд, общий слой последним.

    Корень — каталог, чьи подкаталоги — namespace-ы (как сам `py_modules`: пакет
    `ci_/` с файлами `ci_*.py`); опись берётся тем же `tool_catalog`, отдельного
    сканера для проекта нет. Повторяющиеся пути считаются один раз. Несуществующий
    или пустой **проектный** корень — не ошибка: он уходит в `skipped`; пустой общий
    слой молча даёт пустую выдачу, как и раньше.

    Args:
        extra: корни из `--root`; к ним добавляются пути из `TOOL_FIND_ROOTS`.
        root: общий слой; пусто — тот, где лежит `tool_catalog`.

    Returns:
        (bases, skipped): bases — `{base, tag, default, records}` в порядке
        ранжирования; skipped — пути пропущенных **заданных** проектных корней.
    """
    default = Path(root) if root else TOOL_CATALOG_ROOT
    if isinstance(extra, (str, Path)):  # один корень строкой не должен разбиться посимвольно
        extra = [extra]
    given = [item for item in (extra or []) if str(item).strip()]
    env = os.environ.get(TOOL_FIND_ROOTS_ENV, '')
    given += [item for item in env.split(os.pathsep) if item.strip()]

    bases: list[dict] = []
    skipped: list[str] = []
    seen: set[str] = set()
    # Заданные корни отключают авто-поиск: раз человек назвал корни — порядок его.
    todo = [(item, True) for item in given]
    todo += [(item, False) for item in ([] if given else _auto_roots())]
    todo.append((default, False))

    for item, is_project in todo:
        base = Path(item).resolve()
        if str(base) in seen:
            continue
        seen.add(str(base))

        records = _scan(base)
        if not records:
            if is_project:
                skipped.append(str(base))
            continue

        bases.append({
            'base': base,
            'tag': _tag(base),
            'default': str(base) == str(Path(default).resolve()),
            'records': records,
        })

    # Порядок решает ничьи: проектные корни раньше общего слоя, внутри порядка — как даны.
    bases.sort(key=lambda item: item['default'])

    return bases, skipped


def _scan(base: Path) -> list[dict]:
    """Опись корня один раз за процесс: заголовок и поиск зовут `_roots` вдвоём.

    Кэш живёт до конца запуска — для CLI это секунды экономии без потери свежести
    (файлы за один запуск не меняются). Выдача копирует записи, кэш не пачкается.
    """
    if not base.is_dir():
        return []
    if str(base) not in _ROOTS_SCAN:
        _ROOTS_SCAN[str(base)] = tool_catalog(base)
    return _ROOTS_SCAN[str(base)]


def _auto_roots() -> list[Path]:
    """Корень проекта сам, из cwd: `src/` git toplevel-а, полный namespace-ов.

    Глобальная инструкция зовёт поиск из каталога проекта без `--root`; без этого
    авто-корня проектные инструменты (`src/provider_/…`) остаются невидимыми, и
    агент пишет своё поверх готового. Нет git, нет `src` или в нём нет `*_` — не
    предупреждение, а молчание: cwd бывает любым каталогом.
    """
    top = _git_toplevel(Path.cwd())
    if top is None:
        return []
    src = top / 'src'
    return [src] if _has_namespaces(src) else []


def _git_toplevel(start: Path) -> Path | None:
    """Ближайший предок с `.git` — то же, что `git rev-parse --show-toplevel`."""
    for base in (start, *start.parents):
        if (base / '.git').exists():
            return base
    return None


def _has_namespaces(base: Path) -> bool:
    """`src` — корень инструментов, если под ним есть каталоги вида `dashboard_/`."""
    if not base.is_dir():
        return False
    return any(p.is_dir() and len(p.name) > 1 and p.name.endswith('_')
               for p in base.iterdir())


def _roots_line(bases: list[dict]) -> str:
    """Заголовок выдачи: какие корни реально прошли поиск, в порядке ранжирования."""
    return 'Корни поиска: ' + ', '.join(f"[{base['tag']}]" for base in bases)


def _tag(base: Path) -> str:
    """Короткая метка корня для выдачи: `cashier-service-ai/src`, `py_modules`."""
    base = Path(base).resolve()
    if base.name == 'py_modules':
        return base.name
    return f'{base.parent.name}/{base.name}' if base.parent.name else (base.name or '.')


def _run(base: Path, where: str) -> str:
    """Как запустить найденный модуль: `bin/cai <module>` или `python -m <ns>.<module>`."""
    module = where[:-3].replace('/', '.') if where.endswith('.py') else where
    if (base.parent / 'bin' / 'cai').is_file():  # у корня `src` сосед — `bin` проекта
        return f'bin/cai {module}'
    return f'python -m {module}'


def _namespaces(records: list[dict]) -> list[tuple]:
    """Namespace-ы описи: `(имя, функций, из них с CLI)` по убыванию размера."""
    counts: dict[str, list] = {}
    for record in records:
        if record['kind'] != 'func':
            continue
        space = record['where'].split('/')[0]
        row = counts.setdefault(space, [0, 0])
        row[0] += 1
        row[1] += 1 if record['cli'] else 0

    return sorted(((space, row[0], row[1]) for space, row in counts.items()),
                  key=lambda item: (-item[1], item[0]))


def _warn_roots(skipped: list[str]) -> None:
    """Одна строка про пропущенные корни: отсутствие корня — не ошибка запуска."""
    if skipped:
        print(f'⚠ Корни пропущены (нет или пусты): {", ".join(skipped)}', file=sys.stderr)


def _tokens(text: str) -> list[str]:
    """Слова строки: нижний регистр, `ё`→`е`, без коротких и без слов-пустышек.

    Клавиша `ё` — редкая, половина запросов приходит с `е`; в корпусе то же:
    «отчёт» и «отчета» — одно слово, а не две разные основы.
    """
    return [word for word in TOOL_FIND_SPLIT.split(text.lower().replace('ё', 'е'))
            if len(word) >= 3 and word not in TOOL_FIND_STOP]


@lru_cache(maxsize=None)
def _stem(word: str) -> str:
    """Корень русского слова: снято самое длинное из частых окончаний.

    Снимает только то окончание, после которого остаётся не короче
    `TOOL_FIND_MIN_ROOT`: «вкладку» и «вкладки» сводятся к «вкладк», а «год»
    остаётся «год» — нечего снимать. Латиницу не трогает: там формы редкие,
    для них таблица синонимов.
    """
    if not TOOL_FIND_CYRILLIC.search(word):
        return word

    for ending in TOOL_FIND_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= TOOL_FIND_MIN_ROOT:
            return word[:-len(ending)]

    return word


@lru_cache(maxsize=None)
def _synonym_groups() -> tuple[tuple[str, ...], ...]:
    """Группы синонимов из `tool_find_synonyms.txt`; нет файла — пустая доводка.

    Каждая строка — группа слов через `;`; слова разбираются тем же `_tokens`,
    так что пробелы и регистр в таблице не важны. Пустые строки и строки с `#`
    пропускаются.
    """
    try:
        lines = TOOL_FIND_SYNONYMS_FILE.read_text(encoding='utf-8').splitlines()
    except OSError:
        return ()

    groups = []
    for line in lines:
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        words = []
        for member in line.split(';'):
            words += [w for w in _tokens(member) if w not in words]
        if len(words) > 1:
            groups.append(tuple(words))

    return tuple(groups)


def _expand(word: str) -> list[str]:
    """Другие слова группы данного слова: своя форма, перевод, предметное прозвище.

    Слово принадлежит группе, если равно или после снятия окончания равно её
    слову — так «зависшую» тянет за собой «отвечает», а `chrome` — `browser`.
    """
    stem = _stem(word)
    out = []
    for group in _synonym_groups():
        if any(other == word or _stem(other) == stem for other in group):
            out += [other for other in group
                    if other != word and other not in out and _stem(other) != stem]

    return out


def _is_test(record: dict) -> bool:
    """Тестовая ли запись: файл `*_test.py` или имя `test_*`."""
    return record['where'].endswith('_test.py') or (
        record['kind'] == 'func' and record['name'].startswith('test_'))


def _module_of(record: dict) -> str:
    """Модуль, к которому относится запись: у теста — проверяемый им файл.

    `browser_cdp_unstick_test.py` проверяет `browser_cdp_unstick.py`, и именно
    его функции должны получать вес находки-теста.
    """
    where = record['where']
    if where.endswith('_test.py'):
        return where[:-len('_test') - len('.py')] + '.py'

    return where


def _drop_tests(records: list[dict], rank_of: list[int],
                score: dict[int, float], covered: dict[int, dict]) -> None:
    """Убрать тесты из выдачи, передав их вес функциям проверяемого модуля.

    Тест отвечает на вопрос «проверено ли», а не «чем это делают»; его заголовок
    («закрывается только зависшая») описывает проверку тем же языком, каким
    человек описывает задачу, — и лезет в выдачу впереди самой функции. Вес
    совпавшего теста уходит функциям его модуля с множителем
    `TOOL_FIND_TEST_BOOST`, качество покрытия — с тем же множителем.

    От тестов модуля берётся лучшая находка, а не сумма: иначе вес растёт с числом
    тестов, и подробно покрытый модуль всплывает на любом запросе с общими словами
    (2026-12-06: сорок тестов `browser_read` подняли `browser_read_squeeze` с 35
    до 111 на «подключиться по CDP и прочитать страницу»).
    """
    pals: dict[tuple, list[int]] = {}
    for index, record in enumerate(records):
        if record['kind'] == 'func' and not _is_test(record):
            pals.setdefault((rank_of[index], _module_of(record)), []).append(index)

    top: dict[int, float] = {}
    for index in [i for i in score if _is_test(records[i])]:
        own, cov = score.pop(index), covered.pop(index, {})
        for target in pals.get((rank_of[index], _module_of(records[index])), ()):
            top[target] = max(top.get(target, 0.0), own)
            best = covered.setdefault(target, {})
            for want, kin in cov.items():
                if best.get(want, 0.0) < kin * TOOL_FIND_TEST_BOOST:
                    best[want] = kin * TOOL_FIND_TEST_BOOST

    for target, own in top.items():
        score[target] = score.get(target, 0.0) + TOOL_FIND_TEST_BOOST * own


def _kinship(want: str, token: str, stem_token: str = '') -> float:
    """Родство двух слов: та же словоформа, одно начало или лишь общий кусок.

    Различать два последних обязательно. Общее начало — почти всегда то же слово в
    другой форме («картинка» и «картинке»). Кусок в середине — часто совпадение
    без смысла: «логин» сидит внутри «залогиниться» по делу, а внутри «каталогинг»
    уже случайно, и цена у такой находки должна быть низкой.

    Сравнение идёт дважды: по слова в том виде, как они стоят, и по снятым
    окончаниям. Равные корни — то же слово в другом падеже или лице, цена 1.0;
    начало и кусок меряются и так, и так — «закрыть» и «закрывается» сходятся
    через общий корень «закрыв».
    """
    if want == token:
        return 1.0

    stem_want = _stem(want)
    if stem_want and stem_want == (stem_token or _stem(token)):
        return 1.0

    best = 0.0
    for left, right in ((want, token), (stem_want, stem_token or _stem(token))):
        if len(left) < TOOL_FIND_MIN_STEM or len(right) < TOOL_FIND_MIN_STEM:
            continue

        limit = min(len(left), len(right))
        same = 0
        while same < limit and left[same] == right[same]:
            same += 1

        if same >= TOOL_FIND_MIN_STEM:
            best = max(best, TOOL_FIND_PREFIX)
        elif left in right or right in left:
            best = max(best, TOOL_FIND_FRAGMENT)

    return best


if __name__ == '__main__':
    main()
