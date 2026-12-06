"""
Цепочка инструментов по многошаговому запросу: каждый шаг ищется отдельно, шаги согласуются областями.

`tool_find` отвечает на один вопрос одним списком; человек же спрашивает сразу несколько:
«сделать отчёт человеческим языком, потом в PDF, потом отправить клиенту в WhatsApp».
Одним мешком слов такой запрос размазывает ранжирование — слова соседних шагов топят
нужное (первого шага в выдаче может не оказаться вовсе). Здесь запрос режется на шаги
(«потом», «→», «->», «;» — всегда; «после», «затем», «далее» — только на границе
части), и у каждого свой поиск.

Две доводки, обе замерены на трёх цепочках из 13 шагов с известным ответом:

* **Формулировки через `|`**: `убрать канцелярит | текст понятным человеку; в PDF | …`.
  Каждая ищется отдельно, кандидаты шага — голосованием: сначала в скольких формулировках
  всплыл, потом сумма `1/(ранг+1)`; темы документации — после функций. Первым верный
  9/13 → 11/13, в первых двух — 11/13 → 13/13. Сумма рангов без счёта формулировок в
  прототипе вышла хуже — порядок ключа не случаен.
* **Связанность областей** (`tool_find_affinity`): из топа каждого шага выбирается то
  сочетание, где соседние шаги из теснее связанных namespace. Предназначена для ошибки
  «не та область». ⚠ На замере пользы пока не показала: обе оставшиеся ошибки — внутри
  одной области, а межобластную («скриншот телефона» → `dsh_board_ask`) уже чинит
  голосование. Не ухудшила ни одного шага; доказательство пользы — на большем наборе.

Хранимых рецептов нет намеренно: цепочка собирается заново на каждый запрос, связанность
считается из импортов и журнала — устаревать нечему.

    python -m tool_.tool_find_steps "отчёт простым языком, потом в PDF, потом отправить в WhatsApp"
    python -m tool_.tool_find_steps "разбудить экран | включить экран телефона; снять скриншот | снимок экрана устройства"

⚠ Связанность не различает инструменты **одной** области (`ssh_put` против `ssh_x`) — у
них одни соседи. Против этого — формулировки и две находки на шаг: в первых двух верный
стоял во всех 13 шагах замера.
"""
import itertools
import re
import sys
from collections import defaultdict
from pathlib import Path

# Файл запускают и путём (`python3 py_modules/tool_/tool_find_steps.py`). Тогда первым в
# путях лежит каталог файла, и `import tool_` находит соседний модуль вместо пакета.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_.tool_catalog import TOOL_CATALOG_ROOT, tool_catalog_cli_mark
from tool_.tool_find import TOOL_FIND_WEAK, tool_find
from tool_.tool_find_affinity import tool_find_affinity, tool_find_affinity_namespace, tool_find_affinity_pair

TOOL_FIND_STEPS_PER_STEP = 2        # находок на шаг в выдаче
TOOL_FIND_STEPS_PROBE = 3           # кандидатов при проверке части мягким разделителем
TOOL_FIND_STEPS_POOL = 5            # находок на одну формулировку для голосования
TOOL_FIND_STEPS_CHOICE = 3          # кандидатов шага, между которыми выбирает связанность
TOOL_FIND_STEPS_AFFINITY = 0.1      # вес связанности соседних шагов (0–10) против голосов
TOOL_FIND_STEPS_MIN_WORDS = 2       # значимых слов в части: меньше — это не самостоятельная задача
TOOL_FIND_STEPS_MIN_WORD = 3        # длина слова, короче не считается значимым
TOOL_FIND_STEPS_PUNCT = ' \t.,;:!?-–—()[]{}«»"\'…/\\'

TOOL_FIND_STEPS_WORD = re.compile(r'[a-zа-яё]+')

# Жёсткие разделители режут всегда: они называют последовательность действий,
# перепутать их с предметом запроса нельзя. «после», «затем» и «далее» — не всегда:
# внутри части «логи после выкладки» это модификатор слова, а не порядок шагов, и
# разрез по нему даёт мусорный шаг («выкладки»; живой промах 05.12.2026). Они режут
# только на границе части — в начале, после запятой или точки с запятой — или в
# оборотах «после этого», «после чего», «а после».
TOOL_FIND_STEPS_HARD = re.compile(
    r'and\s+then'
    r'|\bа\s+после\b(?:\s+(?:этого|чего))?'
    r'|после\s+(?:этого|чего)\b'
    r'|(?:^|(?<=[,;]))\s*(?:после(?:\s+(?:этого|чего))?|затем|далее)\b'
    r'|->|→|;|\b(?:потом|then)\b', re.IGNORECASE)

# Мягкие — запятая и союз: режут только когда каждая часть уверенно ищется сама.
TOOL_FIND_STEPS_SOFT = re.compile(r',|\bи\b|\band\b', re.IGNORECASE)

TOOL_FIND_STEPS_VARIANT = '|'       # разделитель формулировок одного шага


def tool_find_steps_split(query: str, search=None) -> list[str]:
    """Разбить запрос на шаги: «сделай А, потом Б» — два отдельных вопроса к поиску.

    Жёсткие разделители («потом», «then», «and then», «→», «->», «;», регистр не важен,
    только целые слова) режут всегда. «Затем», «далее» и «после» — только на границе
    части: в начале запроса, после запятой или точки с запятой, либо в оборотах
    «после этого», «после чего», «а после». Мягкие (запятая, союз «и» / «and») режут
    лишь когда каждая получившаяся часть ищется уверенно: не меньше двух значимых слов
    и лучшее `coverage` не ниже `TOOL_FIND_WEAK` — иначе части остаются склеенными.

    Args:
        query: что нужно сделать, возможно несколькими действиями в одну строку.
        search: callable `(text, limit=N) -> list[dict]` для мягкой проверки;
            по умолчанию `tool_find`.

    Returns:
        list[str]: шаги по порядку запроса; шага нет — список с исходным запросом.
        Формулировки шага (`a | b`) остаются внутри шага строкой.

    ⚠ «картинки и видео» остаётся одним шагом: по одному слову в части — это слова
    одного запроса, а не две задачи; по отдельности они ищутся хуже, чем вместе.

    ⚠ «проверить логи после выкладки» остаётся одним шагом: внутри части «после» —
    модификатор слова («логи — после чего?»), а не порядок действий; разрез по нему
    рождал мусорный шаг «выкладки».

    ⚠ Шаг с формулировками (`|`) мягкими разделителями не режется: запятая внутри
    формулировки — её слова, шаги в таком запросе разделяют `;` или «потом».
    """
    probe = search or tool_find

    hard = [item for item in (_tidy(p) for p in TOOL_FIND_STEPS_HARD.split(query)) if item]
    steps: list[str] = []

    for piece in hard:
        soft = [item for item in (_tidy(p) for p in TOOL_FIND_STEPS_SOFT.split(piece)) if item]
        if (TOOL_FIND_STEPS_VARIANT not in piece and len(soft) > 1
                and all(_piece_strong(p, probe) for p in soft)):
            steps += soft
        else:
            steps.append(piece)

    return steps if len(steps) != 1 else [query.strip()]


def tool_find_steps(query: str, per_step: int = TOOL_FIND_STEPS_PER_STEP, root=None,
                    roots=None, search=None, affinity=None) -> dict:
    """Найти цепочку инструментов: инструмент на каждый шаг, шаги согласованы связанностью областей.

    Args:
        query: что нужно сделать; режется на шаги — `tool_find_steps_split`; формулировки
            одного шага — через `|`.
        per_step: не больше скольких находок на шаг.
        root: корень py_modules; пусто — тот, где лежит этот файл.
        roots: дополнительные корни проекта — тот же смысл, что `--root` у `tool_find`.
        search: callable `(text, limit=N) -> list[dict]`; по умолчанию `tool_find`
            с переданными root/roots.
        affinity: таблица `tool_find_affinity` (тесты); по умолчанию считается по тем же
            корням и журналу — только когда шагов больше одного.

    Returns:
        dict: `steps` — список `{'text', 'variants', 'found', 'weak', 'seen', 'moved'}`:
        `found` — находки шага, первой — выбранная в цепочку; `seen` — в скольких
        формулировках она всплыла; `moved` — связанность поменяла первое место шага;
        `weak` — лучшее `coverage` шага по всем формулировкам ниже `TOOL_FIND_WEAK`
        либо находок нет вовсе.

    ⚠ Цепочка выбирается перебором топ-`TOOL_FIND_STEPS_CHOICE` каждого шага: на шести
    шагах это 729 сочетаний — мгновенно; к десяткам шагов перебор не масштабируется.
    """
    probe = search or (lambda text, limit: tool_find(text, limit=limit, root=root, roots=roots))

    steps = []
    for text in tool_find_steps_split(query, search=probe):
        variants = [v for v in (_tidy(p) for p in text.split(TOOL_FIND_STEPS_VARIANT)) if v] or [text]
        pool, best = _vote(variants, probe)
        steps.append({'text': text, 'variants': variants, 'pool': pool,
                      'weak': not pool or best < TOOL_FIND_WEAK})

    if len(steps) > 1 and any(step['pool'] for step in steps):
        if affinity is None:
            affinity = tool_find_affinity(_affinity_roots(root, roots))
        _choose(steps, affinity)

    for step in steps:
        pool = step.pop('pool')
        step['found'] = [entry['record'] for entry in pool][:per_step]
        step['seen'] = pool[0]['seen'] if pool else 0
        step.setdefault('moved', False)
    return {'steps': steps}


def tool_find_steps_text(result: dict) -> str:
    """Выдача по шагам тем же текстом, которым её печатает CLI: шаги, голоса, слабые места.

    Args:
        result: что вернула `tool_find_steps()`.

    Returns:
        str: заголовок «Цепочка из N …»; на шаг — строка с выбранной находкой (вес,
        метка CLI, «в K/N формулировках»), ниже — строка запуска, если у находки есть
        поле `run` (проектные корни), и «wraps: …», если находка — обёртка найденной
        функции; ещё ниже — «ещё:» на остальные; шаг слабый — «⚠ слабо — спросите
        иначе», пустой — «— не нашлось», выбор по связанности — «↺ по связи с соседними
        шагами».
    """
    steps = result['steps']
    lines = [f'Цепочка из {len(steps)} {_count_form(len(steps))}:']

    for number, step in enumerate(steps, 1):
        label = ' | '.join(step.get('variants') or [step['text']])
        if not step['found']:
            lines.append(f'  {number}. «{label}» — не нашлось')
            continue

        top = step['found'][0]
        head = f"  {number}. «{label}» → {top['name']}"
        if top['kind'] == 'func':
            head += tool_catalog_cli_mark(top)
        head += f"  (вес {top.get('weight', 0.0):.1f})"
        if len(step.get('variants') or []) > 1:
            head += f"  в {step.get('seen', 0)}/{len(step['variants'])} формулировках"
        if step.get('moved'):
            head += '  ↺ по связи с соседними шагами'
        if step['weak']:
            head += '  ⚠ слабо — спросите иначе'
        lines.append(head)

        # команда запуска — когда она есть: поле `run` носят записи проектных корней,
        # у общего слоя его нет, а `python -m …` под каждым вторым шагом — шум.
        if top.get('run'):
            lines.append(f'       запуск: {top["run"]}')
        if top.get('wraps'):
            lines.append(f'       wraps: {top["wraps"]}')

        for extra in step['found'][1:]:
            tail = extra['where'] + (f":{extra['name']}" if extra['kind'] == 'func' else '')
            lines.append(f'       ещё: {tail}')

    return '\n'.join(lines)


# ── детали реализации ──

def _tidy(text: str) -> str:
    """Хвосты разделителей с краёв части: пробелы и пунктуация, буквы внутри целы."""
    return text.strip().strip(TOOL_FIND_STEPS_PUNCT).strip()


def _piece_strong(piece: str, probe) -> bool:
    """Часть режется мягким разделителем: два значимых слова и уверенный поиск."""
    if _words_count(piece) < TOOL_FIND_STEPS_MIN_WORDS:
        return False
    best = max((r.get('coverage', 0.0) for r in probe(piece, limit=TOOL_FIND_STEPS_PROBE)),
               default=0.0)
    return best >= TOOL_FIND_WEAK


def _words_count(text: str) -> int:
    """Слов из букв длиной не короче `TOOL_FIND_STEPS_MIN_WORD` (`ё` → `е`, как в поиске)."""
    return sum(1 for word in TOOL_FIND_STEPS_WORD.findall(text.lower().replace('ё', 'е'))
               if len(word) >= TOOL_FIND_STEPS_MIN_WORD)


def _vote(variants: list, probe) -> tuple:
    """Кандидаты шага голосованием формулировок; вернуть (пул по убыванию, лучшее coverage).

    Ключ порядка — сначала в скольких формулировках кандидат всплыл, потом сумма
    `1/(ранг+1)`: так на замере верный стоял в первых двух во всех 13 шагах.
    Темы документации идут после функций: шаг цепочки — инструмент, а тема с
    общими словами («отчёт», «экран») иначе занимает его место и ход выбора.
    """
    votes, seen, records = defaultdict(float), defaultdict(int), {}
    best = 0.0
    for variant in variants:
        for rank, record in enumerate(list(probe(variant, limit=TOOL_FIND_STEPS_POOL))[:TOOL_FIND_STEPS_POOL]):
            key = (record.get('where'), record.get('name'))
            votes[key] += 1 / (rank + 1)
            seen[key] += 1
            records.setdefault(key, record)
            best = max(best, record.get('coverage', 0.0))
    order = sorted(votes, key=lambda k: (records[k].get('kind') == 'topic', -seen[k], -votes[k]))
    return [{'record': records[k], 'votes': votes[k], 'seen': seen[k]} for k in order], best


def _choose(steps: list, affinity: dict) -> None:
    """Сочетание топов шагов с наибольшей суммой голосов и связанности соседей;
    одна запись не встаёт на два шага сразу; выбранное — вперёд пула."""
    options = [[e for e in step['pool'] if e['record'].get('kind') != 'topic'][:TOOL_FIND_STEPS_CHOICE]
               or step['pool'][:1] or [None] for step in steps]

    def total(combo):
        # ⚠ `seen` в счёте обязателен: порядок пула — сперва `seen`, потом голоса; без него
        # первый из одной формулировки (голос 1.0) обгонял всплывшего во всех (0.5) и
        # перебор переставлял шаг даже внутри одной области, где связанность равна
        score = sum(entry['seen'] + entry['votes'] for entry in combo if entry)
        for left, right in zip(combo, combo[1:]):
            if left and right:
                score += TOOL_FIND_STEPS_AFFINITY * tool_find_affinity_pair(
                    tool_find_affinity_namespace(left['record']),
                    tool_find_affinity_namespace(right['record']), affinity)
        return score

    # ⚠ Одна запись — один шаг: связанность внутри одной области максимальна (10), и без
    # этого фильтра запись соседнего шага из той же области выигрывала у сильной своей
    # находки шага и вставала на два шага сразу («отчёт простым языком» и «в PDF» — оба
    # на pdf_report_build, хотя у первого свой №1 — text_humanize).
    def distinct(combo):
        keys = [(e['record'].get('where'), e['record'].get('name')) for e in combo if e]
        return len(set(keys)) == len(keys)

    best = max((combo for combo in itertools.product(*options) if distinct(combo)), key=total)
    for step, entry in zip(steps, best):
        if entry and step['pool'] and entry is not step['pool'][0]:
            step['pool'].remove(entry)
            step['pool'].insert(0, entry)
            step['moved'] = True


def _affinity_roots(root, roots) -> list:
    """Корни для связанности: проектные, если заданы, и общий слой."""
    extra = [roots] if isinstance(roots, (str, Path)) else list(roots or [])
    return [*extra, root or TOOL_CATALOG_ROOT]


def _count_form(count: int) -> str:
    """Родительный падеж счётчика: «из 1 шага», «из 3 шагов»."""
    return 'шага' if count % 10 == 1 and count % 100 != 11 else 'шагов'


def _main() -> None:
    """CLI: `python -m tool_.tool_find_steps «запрос» [--per-step N] [--root DIR]`."""
    import argparse

    ap = argparse.ArgumentParser(
        description='Многошаговый запрос — цепочка инструментов: запрос режется на шаги '
                    '(«потом», «;»), у шага может быть несколько формулировок через «|».')
    ap.add_argument('query', nargs='*', help='что нужно сделать, возможно несколькими действиями')
    ap.add_argument('--per-step', type=int, default=TOOL_FIND_STEPS_PER_STEP, metavar='N',
                    help='сколько находок показывать на шаг')
    ap.add_argument('--root', action='append', default=[], metavar='DIR',
                    help='каталог проекта, чьи подкаталоги — namespace-ы; повторяемо')
    ns = ap.parse_args()

    result = tool_find_steps(' '.join(ns.query), per_step=ns.per_step, roots=ns.root)
    print(tool_find_steps_text(result))
    _log(result)


def _log(result: dict) -> None:
    """Каждый шаг — событие `find` журнала `tool_usage`: его видят счётчик поисков и `tool_find_grow`.

    ⚠ Без этого цепочка невидима журналу: `tool_find` пишет событие только из своего CLI,
    а здесь он зовётся функцией. Запись не бросает.
    """
    from tool_.tool_usage import TOOL_USAGE_HITS, tool_usage_key, tool_usage_log
    for step in result['steps']:
        found = step.get('found', [])
        keys = list(dict.fromkeys(k for k in (tool_usage_key(f) for f in found) if k))[:TOOL_USAGE_HITS]
        best = max((f.get('coverage', 0.0) for f in found), default=0.0)
        tool_usage_log('find', 'tool_find_steps', query=step['text'], hits=keys, n=len(found),
                       best=round(best, 2), weak=bool(step.get('weak')), repo=Path.cwd().name)


if __name__ == '__main__':
    _main()
