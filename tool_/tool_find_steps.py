"""
Режим шагов поиска: многоступенчатый запрос — цепочка инструментов, каждый — своим запросом.

`tool_find` отвечает на один вопрос одним списком; человек же спрашивает сразу несколько:
«сделать отчёт человеческим языком, потом в PDF, потом отправить клиенту в WhatsApp».
Разрезанный по разделителям («потом», «затем», «→», «;») и спросанный по частям, каждый
шаг находит своё: шумные слова соседних шагов больше не размазывают ранжирование.

Вторая половина — готовые рецепты: если функция уже умеет проходить весь путь сразу,
она лучше трёх отдельных находок. Объявляет она это строкой докстринга
«Цепочка: text_humanize → pdf_report_build → whatsapp_draft» (стрелка «→» или «->»).
Рецепт засчитывается, когда минимум два имени его цепочки нашлись на разных шагах —
в том же порядке, что и шаги.

⚠ Строки «Цепочка:» в докстрингах слоя нет — раздел `recipes` пуст: рецепты не
выдумываются, а только читаются из деклараций самих функций.
"""
import re
import sys
from pathlib import Path

# Файл запускают и путём (`python3 py_modules/tool_/tool_find_steps.py`). Тогда первым в
# путях лежит каталог файла, и `import tool_` находит соседний модуль вместо пакета.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_.tool_catalog import tool_catalog, tool_catalog_cli_mark
from tool_.tool_find import TOOL_FIND_WEAK, tool_find

TOOL_FIND_STEPS_PER_STEP = 2        # находок на шаг в выдаче
TOOL_FIND_STEPS_PROBE = 3           # кандидатов при проверке части мягким разделителем
TOOL_FIND_STEPS_MIN_WORDS = 2       # значимых слов в части: меньше — это не самостоятельная задача
TOOL_FIND_STEPS_MIN_WORD = 3        # длина слова, короче не считается значимым
TOOL_FIND_STEPS_PUNCT = ' \t.,;:!?-–—()[]{}«»"\'…/\\'

TOOL_FIND_STEPS_WORD = re.compile(r'[a-zа-яё]+')

# Жёсткие разделители режут всегда: они называют последовательность действий,
# перепутать их с предметом запроса нельзя.
TOOL_FIND_STEPS_HARD = re.compile(
    r'and\s+then|после\s+этого|->|→|;|\b(?:потом|затем|после|далее|then)\b', re.IGNORECASE)

# Мягкие — запятая и союз: режут только когда каждая часть уверенно ищется сама.
TOOL_FIND_STEPS_SOFT = re.compile(r',|\bи\b|\band\b', re.IGNORECASE)

# Строка докстринга «Цепочка: a → b → c» — декларация готового рецепта.
TOOL_FIND_STEPS_RECIPE = re.compile(r'^[ \t]*Цепочка[ \t]*:[ \t]*(.+?)[ \t]*$', re.MULTILINE)
TOOL_FIND_STEPS_ARROW = re.compile(r'\s*(?:→|->)\s*')


def tool_find_steps_split(query: str, search=None) -> list[str]:
    """Разбить запрос на шаги: «сделай А, потом Б» — два отдельных вопроса к поиску.

    Жёсткие разделители («потом», «затем», «после этого», «после», «далее», «→»,
    «->», «;», «then», «and then», регистр не важен, только целые слова) режут всегда.
    Мягкие (запятая, союз «и» / «and») режут лишь когда каждая получившаяся часть
    ищется уверенно: не меньше двух значимых слов и лучшее `coverage` не ниже
    `TOOL_FIND_WEAK` — иначе части остаются склеенными.

    Args:
        query: что нужно сделать, возможно несколькими действиями в одну строку.
        search: callable `(text, limit=N) -> list[dict]` для мягкой проверки;
            по умолчанию `tool_find`. Подменяется в тестах и там, где нужно
            передать свои корни.

    Returns:
        list[str]: шаги по порядку запроса; шага нет — список с исходным запросом.

    ⚠ «картинки и видео» остаётся одним шагом: по одному слову в части — это слова
    одного запроса, а не две задачи; по отдельности они ищутся хуже, чем вместе.

    ⚠ Мягкая проверка режет фрагмент целиком или не режет вовсе: из «А, и Б, и В»
    получаются либо три шага (когда все части уверенные), либо один — «А, и Б, и В».
    """
    probe = search or tool_find

    hard = [item for item in (_tidy(p) for p in TOOL_FIND_STEPS_HARD.split(query)) if item]
    steps: list[str] = []

    for piece in hard:
        soft = [item for item in (_tidy(p) for p in TOOL_FIND_STEPS_SOFT.split(piece)) if item]
        if len(soft) > 1 and all(_piece_strong(p, probe) for p in soft):
            steps += soft
        else:
            steps.append(piece)

    return steps if len(steps) != 1 else [query]


def tool_find_steps(query: str, per_step: int = TOOL_FIND_STEPS_PER_STEP, root=None,
                    roots=None, search=None, catalog=None) -> dict:
    """Найти инструмент на каждый шаг многоступенчатого запроса и готовые рецепты.

    Args:
        query: что нужно сделать; режется на шаги — `tool_find_steps_split`.
        per_step: не больше скольких находок на шаг.
        root: корень py_modules; пусто — тот, где лежит этот файл.
        roots: дополнительные корни проекта — тот же смысл, что `--root` у `tool_find`.
        search: callable `(text, limit=N) -> list[dict]`; по умолчанию `tool_find`
            с переданными root/roots.
        catalog: опись, из которой читаются рецепты; по умолчанию `tool_catalog(root)`.

    Returns:
        dict: `steps` — список `{'text', 'found', 'weak'}`; `weak` — лучшее
        `coverage` шага ниже `TOOL_FIND_WEAK` либо находок нет вовсе. `recipes` —
        список `{'record', 'chain', 'covers'}` (`covers` — индексы покрытых шагов),
        отсортированный по числу покрытых шагов убыванию.

    ⚠ Рецепт — функция, объявившая в докстринге строку «Цепочка: a → b → c»
    (стрелка «→» или «->»). Нет в слое таких строк — `recipes` пуст: рецепты
    не выдумываются, а читаются из деклараций; заводят их там, где один вызов
    честно делает весь путь (см. `whatsapp_report_prepare`).
    """
    probe = search or (lambda text, limit: tool_find(text, limit=limit, root=root, roots=roots))

    steps = []
    for text in tool_find_steps_split(query, search=probe):
        found = list(probe(text, limit=per_step))[:per_step]
        best = max((r.get('coverage', 0.0) for r in found), default=0.0)
        steps.append({'text': text, 'found': found,
                      'weak': not found or best < TOOL_FIND_WEAK})

    records = catalog if catalog is not None else tool_catalog(root)
    recipes = _recipes(records, steps)
    recipes.sort(key=lambda r: (-len(r['covers']), r['record']['where'], r['record']['name']))

    return {'steps': steps, 'recipes': recipes}


def tool_find_steps_text(result: dict) -> str:
    """Выдача по шагам тем же текстом, которым её печатает CLI: шаги, слабые места, рецепты.

    Args:
        result: что вернула `tool_find_steps()`.

    Returns:
        str: заголовок «Цепочка из N …»; на шаг — строка с первой находкой (вес,
        метка CLI), ниже — «ещё:» на остальные; шаг слабый — «⚠ слабо — спросите
        иначе», пустой — «— не нашлось»; рецепты — блоки «✅ Готовый рецепт».
    """
    steps = result['steps']
    lines = [f'Цепочка из {len(steps)} {_count_form(len(steps))}:']

    for number, step in enumerate(steps, 1):
        if not step['found']:
            lines.append(f"  {number}. «{step['text']}» — не нашлось")
            continue

        top = step['found'][0]
        head = f"  {number}. «{step['text']}» → {top['name']}"
        if top['kind'] == 'func':
            head += tool_catalog_cli_mark(top)
        head += f"  (вес {top.get('weight', 0.0):.1f})"
        if step['weak']:
            head += '  ⚠ слабо — спросите иначе'
        lines.append(head)

        for extra in step['found'][1:]:
            tail = extra['where'] + (f":{extra['name']}" if extra['kind'] == 'func' else '')
            lines.append(f'       ещё: {tail}')

    for recipe in result['recipes']:
        lines.append('')
        lines.append('✅ Готовый рецепт покрывает шаги '
                     f"{_range_text(recipe['covers'])} одной командой:")
        lines.append(f"  {recipe['record']['name']} — {recipe['record']['where']}")

    return '\n'.join(lines)


def main() -> None:
    """CLI: `python -m tool_.tool_find_steps «запрос» [--per-step N] [--root DIR]`."""
    import argparse

    ap = argparse.ArgumentParser(
        description='Многоступенчатый запрос — цепочка инструментов: разбить запрос '
                    'на шаги и найти инструмент на каждый шаг, плюс готовые рецепты.')
    ap.add_argument('query', nargs='*', help='что нужно сделать, возможно несколькими действиями')
    ap.add_argument('--per-step', type=int, default=TOOL_FIND_STEPS_PER_STEP, metavar='N',
                    help='сколько находок показывать на шаг')
    ap.add_argument('--root', action='append', default=[], metavar='DIR',
                    help='каталог проекта, чьи подкаталоги — namespace-ы; повторяемо')
    ns = ap.parse_args()

    print(tool_find_steps_text(tool_find_steps(' '.join(ns.query), per_step=ns.per_step,
                                                roots=ns.root)))


# ── детали реализации ──

def _tidy(text: str) -> str:
    """Хвосты разделителей с краёв части: пробелы и пунктуация, буквы внутри целы."""
    return text.strip().strip(TOOL_FIND_STEPS_PUNCT).strip()


def _piece_strong(piece: str, probe) -> bool:
    """Часть режется мягким разделителем: две значимых буквы-слова и уверенный поиск."""
    if _words_count(piece) < TOOL_FIND_STEPS_MIN_WORDS:
        return False
    best = max((r.get('coverage', 0.0) for r in probe(piece, limit=TOOL_FIND_STEPS_PROBE)),
               default=0.0)
    return best >= TOOL_FIND_WEAK


def _words_count(text: str) -> int:
    """Слов из букв длиной не короче `TOOL_FIND_STEPS_MIN_WORD` (`ё` → `е`, как в поиске)."""
    return sum(1 for word in TOOL_FIND_STEPS_WORD.findall(text.lower().replace('ё', 'е'))
               if len(word) >= TOOL_FIND_STEPS_MIN_WORD)


def _recipes(records: list[dict], steps: list[dict]) -> list[dict]:
    """Рецепты описи, покрывающие хотя бы два шага: имена цепочки ищутся по шагам."""
    by_step = [{r['name'] for r in step['found'] if r.get('kind') == 'func'} for step in steps]
    out = []
    for record in records:
        chain = _chain_of(record)
        covers = _covers_of(chain, by_step)
        if len(covers) >= 2:
            out.append({'record': record, 'chain': chain, 'covers': covers})
    return out


def _chain_of(record: dict) -> list[str]:
    """Имена из строки «Цепочка: …» докстринга записи; нет строки — пустой список."""
    line = TOOL_FIND_STEPS_RECIPE.search(record.get('text') or '')
    if not line:
        return []
    return [item for item in (name.strip() for name in TOOL_FIND_STEPS_ARROW.split(line.group(1)))
            if item]


def _covers_of(chain: list[str], by_step: list[set]) -> list[int]:
    """Индексы шагов, которые покрывает цепочка, — по порядку имён, шаги строго вперёд.

    Жадный выбор самого раннего шага для каждого имени: он даёт максимум имён,
    вписывающихся в порядок шагов; имя, которому не нашлось шага вперёд, пропускается.
    """
    covers: list[int] = []
    last = -1
    for name in chain:
        for index in range(last + 1, len(by_step)):
            if name in by_step[index]:
                covers.append(index)
                last = index
                break
    return covers


def _count_form(count: int) -> str:
    """Родительный падеж счётчика: «из 1 шага», «из 3 шагов»."""
    return 'шага' if count % 10 == 1 and count % 100 != 11 else 'шагов'


def _range_text(covers: list[int]) -> str:
    """Шаги для строки рецепта: «1–3» сплошняком (с 1-го номера), иначе «1, 3»."""
    numbers = [index + 1 for index in covers]
    if len(numbers) > 1 and numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f'{numbers[0]}–{numbers[-1]}'
    return ', '.join(str(number) for number in numbers)


if __name__ == '__main__':
    main()
