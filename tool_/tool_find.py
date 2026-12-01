"""
Найти инструмент по намерению: «хочу залогиниться» → чем это здесь делают.

Функций в общем слое больше четырёх сотен, общего реестра нет, и второй вариант уже
существующей функции пишется обычно не от лени — оттого, что первую не нашли. Вход сюда
один: сказать словами, что нужно, и получить короткий список кандидатов с путём и первой
строкой докстринга.

Поиск **лексический**, без эмбеддингов и без индекса на диске: опись собирается обходом
дерева за пару секунд (`tool_catalog`), а слова запроса сводятся со словами описи по
общему куску — так «логин» находит «автоперелогин», а «кадр» — «кадры». Морфологии это
не заменяет, поэтому у функции есть второй режим: когда запрос покрыт слабо, вместо
выдуманной выдачи печатается карта — namespace'ы и темы документации, по которым видно,
куда идти дальше.

Ищем по нескольким слоям: кроме самого `py_modules` — корни проекта (`--root DIR`
повторяемо или `TOOL_FIND_ROOTS` через `os.pathsep`). Корень — каталог, чьи подкаталоги
— namespace-ы (как сам `py_modules`: `ci_/` с файлами `ci_*.py`); опись каждого корня
собирает тот же `tool_catalog`, отдельного сканера нет. Ни `--root`, ни переменной —
корень берётся сам: `src/` git toplevel-а от cwd, если в нём есть каталоги вида `dash_/`.
Заголовок выдачи перечисляет корни, которые реально прошли поиск, — молчаливая слепота
на проектный слой дороже пары секунд на скан. Находки помечены меткой корня
(`[cashier-service-ai/src]`) и строкой запуска (`python -m <ns>.<module>`, а при
`<root>/../bin/cai` — `bin/cai <module>`). Отсутствие или пустота **переданного** корня
— не ошибка: он пропускается одной строкой предупреждения.

Из выдачи тестовый код исключён: файлы `test_*.py` / `*_test.py` и функции `test_*` —
проверки инструментов, а не инструменты; на «скриншоты для отчёта» они только занимают
место кандидатов. Печатается `weight` — тот же ранжир (score × coverage), что и порядок
строк: какой номер напечатан, по тому и сортировка. `ё` в словах свёрнута в `е`, формы
сводятся по основе, а не только по началу: «отчета» находит «отчёт», «поле» — «полях».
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

from tool_.tool_catalog import TOOL_CATALOG_ROOT, tool_catalog

TOOL_FIND_LIMIT = 12
TOOL_FIND_ROOTS_ENV = 'TOOL_FIND_ROOTS'  # дополнительные корни, os.pathsep
TOOL_FIND_MIN_STEM = 5          # общий кусок, с которого слова считаются роднёй
TOOL_FIND_PREFIX = 0.85         # общее начало: «картинка» и «картинке» — одно слово
TOOL_FIND_FRAGMENT = 0.45       # кусок в середине: «логин» внутри «залогиниться» — может, случайность
TOOL_FIND_WEAK = 0.5            # качество совпадения, ниже которого выдача признаётся слабой

# Себя инструмент из выдачи убирает: «ищи инструмент искалкой инструментов» — не ответ,
# а слова примеров из его докстрингов иначе становятся корпусом и ловят чужие запросы.
TOOL_FIND_SELF = 'tool_/tool_find.py'
TOOL_FIND_WEIGHT = {'name': 5.0, 'summary': 3.0, 'where': 3.0, 'text': 1.0}
TOOL_FIND_SPLIT = re.compile(r'[^0-9a-zа-я]+')

# Тестовый код — не инструмент: он проверяет инструменты, а не делает работу, и своими
# словами («джоба», «запись», «uuid») ловит чужие запросы, вставляя проверки в выдачу.
TOOL_FIND_TEST_FILE = re.compile(r'(?:^|/)(?:test_[^/]+|[^/]+_test)\.py$')

# Слова, которыми описывают намерение, а не предмет: в описи они не значат ничего.
TOOL_FIND_STOP = frozenset((
    'как', 'что', 'чем', 'где', 'для', 'это', 'или', 'без', 'над', 'под', 'при',
    'хочу', 'нужно', 'надо', 'мне', 'сделать', 'получить', 'py', 'the', 'and',
))

# Окончания, срезаемые до основы: русские падежные plus английский `'s'`. Срезается
# одно самое длинное; основа короче `TOOL_FIND_STEM_MIN` не остаётся.
TOOL_FIND_SUFFIXES = (
    'иями',
    'иях', 'иям', 'ами', 'ями', 'ого', 'его', 'ому', 'ему', 'ыми', 'ими',
    'ах', 'ях', 'ам', 'ям', 'ых', 'их', 'ов', 'ев', 'ий', 'ый', 'ей', 'ой',
    'ая', 'яя', 'ое', 'ее', 'ые', 'ие', 'ия', 'ии', 'ья', 'ье', 'ом', 'ем',
    'а', 'я', 'у', 'ю', 'ы', 'и', 'е', 'о', 'ь', 'es', 's',
)
TOOL_FIND_STEM_MIN = 3          # дальше этого основа не укорачивается

_ROOTS_SCAN: dict[str, list[dict]] = {}  # опись корня один раз за процесс — см. `_scan`


def tool_find(query: str, limit: int = TOOL_FIND_LIMIT, root=None,
              roots=None) -> list[dict]:
    """Найти инструмент по намерению, сказанному словами.

    Args:
        query: что нужно сделать — «снять экран телефона», «залогиниться в панель».
        limit: сколько кандидатов вернуть.
        root: корень py_modules; пусто — тот, где лежит этот файл.
        roots: дополнительные корни проекта (каталоги, чьи подкаталоги — namespace-ы);
            читаются и из `TOOL_FIND_ROOTS`, параметр их дополняет, а не заменяет.
            Пусты оба — к поиску берётся `src/` git toplevel-а от cwd, если в нём
            есть namespace-ы вида `dash_/`; находятся сами — молча, без предупреждения.

    Returns:
        list[dict]: записи описи (см. `tool_catalog`) с добавленными `score`,
        `coverage` и `weight`. Порядок — по убыванию `weight` (= score × coverage,
        тот же ключ, что печатает CLI); равный вес решает порядок roots и путь.
        Пусто — не нашлось ничего. Тестовые файлы и функции `test_*` из выдачи
        исключены. При нескольких корнях у записи появляется `root` (метка корня),
        а у функций чужого корня — `run` (строка запуска); при одном общем слое
        записей нет — выдача ровно как без этой возможности.

    ⚠ `coverage` важнее `score` и считается **по качеству**, а не по числу слов:
    точное совпадение даёт 1.0, общее начало или та же основа — `TOOL_FIND_PREFIX`,
    кусок в середине слова — всего `TOOL_FIND_FRAGMENT`. Поэтому запрос, совпавший
    одним обрывком, честно проваливается ниже `TOOL_FIND_WEAK`, и CLI печатает карту
    вместо выдуманной выдачи.

    ⚠ Совпадение чисто лексическое. Синонимы без общего корня («залогиниться» и
    «вошедший клиент») не встретятся: для них и существует карта.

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
            if record['where'] == TOOL_FIND_SELF or _is_test(record):
                continue
            record = dict(record)  # опись кэшируется: прогоны не пишут друг другу в словари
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

    for want in set(wanted):
        for token, owners in vocab.items():
            kin = _kinship(want, token)
            if not kin:
                continue
            for index, weight in owners.items():
                score[index] = score.get(index, 0.0) + weight * kin
                best = covered.setdefault(index, {})
                if best.get(want, 0.0) < kin:
                    best[want] = kin

    unique = len(set(wanted))
    coverage = {i: sum(best.values()) / unique for i, best in covered.items()}

    # Ранг — вес, умноженный на покрытие, а не сумма. Иначе одно слово, попавшее
    # в имя функции (вес 5), перевешивает три слова, попавшие в описание темы, —
    # и лучший ответ уезжает вниз, что и случилось на «разовый запрос к базе».
    # Тот же ключ, и тот же номер печатается: что на экране первым, то и выше.
    weight = {i: score[i] * coverage[i] for i in score}
    ranked = sorted(weight, key=lambda i: (-weight[i], rank_of[i], records[i]['where']))

    out = []
    for index in ranked[:limit]:
        record = dict(records[index])
        record['score'] = round(score[index], 2)
        record['coverage'] = round(coverage[index], 2)
        record['weight'] = round(weight[index], 2)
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


def main() -> None:
    """CLI: `python -m tool_.tool_find «намерение» [--limit N] [--root DIR] [--map]`."""
    import argparse

    ap = argparse.ArgumentParser(
        description='Найти инструмент по намерению, сказанному словами: общий слой '
                    'py_modules и корни инструментов проекта.')
    ap.add_argument('query', nargs='*', help='что нужно сделать, обычными словами')
    ap.add_argument('--limit', type=int, default=TOOL_FIND_LIMIT)
    ap.add_argument('--root', action='append', default=[], metavar='DIR',
                    help='каталог проекта, чьи подкаталоги — namespace-ы (`src`); '
                         'повторяемо; ещё корни читаются из TOOL_FIND_ROOTS')
    ap.add_argument('--map', action='store_true',
                    help='не искать, а показать карту namespace по каждому корню и тем')
    ns = ap.parse_args()

    if ns.map or not ns.query:
        _map_print(tool_find_map(roots=ns.root))
        return

    query = ' '.join(ns.query)
    print(_roots_line(_roots(ns.root)[0]))  # что реально ищем — слепоту видно сразу
    found = tool_find(query, limit=ns.limit, roots=ns.root)
    best = max((f['coverage'] for f in found), default=0.0)

    if found:
        _found_print(found)

    if best < TOOL_FIND_WEAK:
        print(f'\n⚠ Запрос «{query}» покрыт слабо'
              f' (качество совпадений {best:.0%}) — выдаче выше верить не стоит:'
              ' слова совпали обрывками, а не целиком.')
        print('  Возьмите namespace или тему с карты ниже и спросите ещё раз'
              ' теми словами, которыми описан модуль.\n')
        _map_print(tool_find_map(roots=ns.root, warn=False))


def _roots(extra=None, root=None) -> tuple[list[dict], list[str]]:
    """Корни поиска: проектные вперёд, общий слой последним.

    Корень — каталог, чьи подкаталоги — namespace-ы (как сам `py_modules`: пакет
    `ci_/` с файлами `ci_*.py`); опись берётся тем же `tool_catalog`, отдельного
    сканера для проекта нет. Повторяющиеся пути считаются один раз. Несуществующий
    или пустой **переданный** корень — не ошибка: он уходит в `skipped`; пустой общий
    слой молча даёт пустую выдачу, как и раньше. Ни `--root`, ни `TOOL_FIND_ROOTS` —
    в игру входит авто-корень от cwd (его пустота молчанием, не предупреждением).

    Args:
        extra: корни из `--root`; к ним добавляются пути из `TOOL_FIND_ROOTS`.
        root: общий слой; пусто — тот, где лежит `tool_catalog`.

    Returns:
        (bases, skipped): bases — `{base, tag, default, records}` в порядке
        ранжирования; skipped — пути пропущенных переданных корней.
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
    """Опись корня один раз за процесс: заголовок и поиск считают корни вдвоём.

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
    предупреждение, а молчание: cwd бывает любым каталогом, и сломанный корень —
    обычный, а не случайный.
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
    """Слова строки: нижний регистр, `ё` → `е`, без коротких и без слов-пустышек.

    Свёртка `ё` — не пуританство, а память клавиатуры: «отчёт» в докстринге и
    «отчета» в запросе — одно слово, а без свёртки у них ещё и разное начало.
    """
    return [word for word in TOOL_FIND_SPLIT.split(text.lower().replace('ё', 'е'))
            if len(word) >= 3 and word not in TOOL_FIND_STOP]


def _is_test(record: dict) -> bool:
    """Тестовая запись: файл `test_*.py` / `*_test.py` или функция `test_*`."""
    return record['kind'] == 'func' and (
        bool(TOOL_FIND_TEST_FILE.search(record['where']))
        or record['name'].startswith('test_'))


def _kinship(want: str, token: str) -> float:
    """Родство двух слов: то же слово, та же основа, одно начало или лишь общий кусок.

    Различать последние три обязательно. Та же основа — то же слово в другой форме
    («поле» и «полях»), и ловится она до проверки длины: у коротких слов общее
    начало часто короче `TOOL_FIND_MIN_STEM`. Общее начало — почти всегда то же
    слово в другой форме («картинка» и «картинке»). Кусок в середине — часто
    совпадение без смысла: «логин» сидит внутри «залогиниться» по делу, а внутри
    «каталогинг» уже случайно, и цена у такой находки должна быть низкой.
    """
    if want == token:
        return 1.0

    if _stem(want) == _stem(token):
        return TOOL_FIND_PREFIX

    if len(want) < TOOL_FIND_MIN_STEM or len(token) < TOOL_FIND_MIN_STEM:
        return 0.0

    limit = min(len(want), len(token))
    same = 0
    while same < limit and want[same] == token[same]:
        same += 1

    if same >= TOOL_FIND_MIN_STEM:
        return TOOL_FIND_PREFIX

    return TOOL_FIND_FRAGMENT if (want in token or token in want) else 0.0


@lru_cache(maxsize=None)
def _stem(word: str) -> str:
    """Основа слова: срезано одно самое длинное окончание, не короче STEM_MIN.

    Стеммера из библиотек здесь нет сознательно: опись — словарь терминов, а не
    живая речь, и пары «поле»/«полях» хватает списку окончаний. Всё, что список
    не срезал, остаётся собой и сравнивается прежними способами — промах только
    в необнаруженное родство, но не в выдуманное.
    """
    for suffix in TOOL_FIND_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= TOOL_FIND_STEM_MIN:
            return word[:-len(suffix)]
    return word


def _found_print(found: list[dict]) -> None:
    """Печать выдачи одним ранжированным списком.

    Функции и темы намеренно не разведены по разделам: раздел ломает порядок, и
    тема, покрывшая запрос на 95%, оказывается под функциями с 33%. Печатается
    `weight` — ключ сортировки: какой номер сверху, тот и больше, без «67% третьей
    после 64%». Покрытие осталось меткой честности, у него своя роль — карта (§5).
    """
    print()
    for item in found:
        if item['kind'] == 'func':
            head = f"🔧 {item['where']}:{item['name']}"
            head += '  [CLI]' if item['cli'] else ''
        else:
            head = f"📄 {item['where']}"

        head += f"  [{item['root']}]" if 'root' in item else ''

        print(f"  {head}  (вес {item['weight']:.1f})")
        if item.get('run'):
            print(f"      запуск: {item['run']}")
        if item['summary']:
            print(f"      {item['summary']}")


def _map_print(chart: dict) -> None:
    """Печать карты: namespace со счётчиком (по каждому корню) и темы одной строкой."""
    parts = chart.get('roots') or [{'tag': '', 'namespaces': chart.get('namespaces', [])}]
    multi = len(parts) > 1

    for part in parts:
        title = '📦 NAMESPACE (функций / из них модулей с CLI)'
        print(f'{title} — [{part["tag"]}]' if multi else title)
        for space, total, cli in part['namespaces']:
            print(f'  {space:<22} {total:>3} / {cli}')
        if multi:
            print()

    print('📄 ТЕМЫ' if multi else '\n📄 ТЕМЫ')
    for name, about in chart['topics']:
        print(f'  {name:<22} {about[:96]}')


if __name__ == '__main__':
    main()
