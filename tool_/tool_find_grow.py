"""
Выращивание таблицы синонимов из слабых запросов: только предложения, никаких правок.

`tool_find` ищет лексически и глохнет на словах, которых нет в описи: журнал
`tool_usage` копит такие запросы с пометкой `weak` (покрытие ниже порога доверия).
Этот модуль читает журнал, находит в запросах слова-сироты — те, что не встречаются
в именах и сводках инструментов, — просит локальную модель `gx10` подобрать им
синонимов из слов самой описи и меряет по живой выдаче, сдвинула бы строка таблицы
результат. Годные строки печатаются для человека; `tool_find_synonyms.txt` здесь
не правится никогда.

    python -m tool_.tool_find_grow [--days N] [--limit N] [--query "..."]
"""
import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Запуск без пакета (`python tool_/tool_find_grow.py`): убрать свой каталог из пути,
# добавить родитель — иначе `tool_` как namespace-пакет не соберётся.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tool_.tool_find as tool_find_mod
from tool_.tool_catalog import tool_catalog
from tool_.tool_usage import tool_usage_load

TOOL_FIND_GROW_LLM = os.environ.get('GX10_BIN', os.path.expanduser('~/.claude/bin/gx10'))
TOOL_FIND_GROW_SYSTEM = ('Подбираешь синонимы для лексического поиска по описи python-'
                         'инструментов; отвечаешь одним JSON без пояснений.')
TOOL_FIND_GROW_TOP = 15          # верхних находок кормят модель списком слов
TOOL_FIND_GROW_CAP = 300         # потолок слов в подсказке модели
TOOL_FIND_GROW_WORDS = 4         # максимум синонимов на одно слово-сироту
TOOL_FIND_GROW_GAIN = 0.1        # на сколько должно вырасти покрытие, чтобы строка годилась
TOOL_FIND_GROW_MIN_WORD = 4      # слово короче — не сирота, а обрывок или частица
TOOL_FIND_GROW_LIMIT = 20        # слабых запросов за прогон
TOOL_FIND_GROW_TIMEOUT = 120     # секунд на один вопрос модели
TOOL_FIND_GROW_STOP = frozenset(tool_find_mod.TOOL_FIND_STOP) | {'чтобы', 'через', 'если', 'когда'}
TOOL_FIND_GROW_HINT = ('Принятые строки дописать в tool_/tool_find_synonyms.txt вручную — '
                       'сам файл здесь не правится.')


def tool_find_grow(days: int = 0, limit: int = TOOL_FIND_GROW_LIMIT, call=None, root=None) -> list:
    """
    Предложения строк таблицы синонимов по слабым запросам журнала.

    Args:
        days: окно журнала в днях; 0 — весь журнал.
        limit: максимум слабых запросов за прогон.
        call: `call(system, prompt) -> str` вместо локальной модели — тест подсовывает свою.
        root: корень описи; пусто — обычные корни `tool_find`.

    Returns:
        Список предложений `tool_find_grow_propose`, пустой когда предложений нет.

    ⚠ Журнал и опись только читаются, `tool_find_synonyms.txt` не трогается. Сбой модели
    на одном запросе не роняет прогон — запрос пропускается, остальные идут дальше.
    """
    vocab = tool_find_grow_vocab(root)
    out = []
    for query in tool_find_grow_weak(days=days)[:limit]:
        try:
            proposal = tool_find_grow_propose(query, vocab=vocab, call=call, root=root)
        except Exception:  # модель или опись сбойнули — пропускаем запрос, не весь прогон
            continue
        if proposal:
            out.append(proposal)
    return out


def tool_find_grow_weak(days: int = 0, path: str = '') -> list:
    """
    Слабые запросы из журнала `tool_usage`: свежие впереди, повторы сняты без учёта регистра.

    Запрос слабый, когда событие `kind == 'find'` помечено `weak` — поиск ответил
    покрытием ниже порога доверия.

    Args:
        days: окно журнала в днях; 0 — весь журнал.
        path: файл журнала; пусто — `TOOL_USAGE_FILE` из окружения или умолчание.

    Returns:
        Запросы без повторов, самый свежий первым.

    ⚠ Журнал только читается.
    """
    out, seen = [], set()
    events = sorted(tool_usage_load(path=path, days=days), key=lambda e: e.get('t', 0), reverse=True)
    for event in events:
        if event.get('kind') != 'find' or not event.get('weak'):
            continue
        query = str(event.get('query') or '').strip()
        if query and query.casefold() not in seen:
            seen.add(query.casefold())
            out.append(query)
    return out


def tool_find_grow_vocab(root=None) -> set:
    """
    Словарь описи: слова имён (разбивая `_`), сводок и строк «Ищут словами» функций.

    Сводки тем в словарь не берутся намеренно: это строки указателя `docs`, в них
    ютятся слова любых сюжетов — такой словарь объявлял бы знакомым что угодно,
    и слов-сирот не осталось бы ни в одном запросе. К каждому слову кладётся и
    корень, чтобы форма «вкладку» считалась знакомой по «вкладка» из описи.

    Args:
        root: корень описи; пусто — обычные корни `tool_find`.

    Returns:
        Слова и их корни, длина не меньше 3, в нижнем регистре.

    ⚠ Ничего не пишет; опись сканируется так же, как сканирует её сам поиск.
    """
    vocab = set()
    for record in tool_catalog(root):
        words = str(record.get('name') or '').replace('_', ' ')
        if record.get('kind') == 'func':
            words += ' ' + str(record.get('summary') or '') + ' ' + str(record.get('search') or '')
        for word in tool_find_mod._tokens(words):  # приватные помощники соседнего модуля
            vocab.add(word)                        # взяты сознательно: сводить слова надо
            vocab.add(tool_find_mod._stem(word))   # ровно как сводит сам поиск, иначе разминуемся
    return vocab


def tool_find_grow_orphans(query: str, vocab) -> list:
    """
    Слова запроса, которых нет в словаре: не короче 4 букв, не пустышка, без знакомой формы.

    Родственная форма считается знакомой: «вкладку», когда в описи есть «вкладка»,
    сиротой не считается — слово покрыто, просто в другом падеже.

    Args:
        query: запрос из журнала.
        vocab: словарь `tool_find_grow_vocab`.

    Returns:
        Сироты по порядку в запросе, без повторов.

    ⚠ Только разбор строк: ничего не читает и не пишет.
    """
    out = []
    for word in tool_find_mod._tokens(query):
        if len(word) < TOOL_FIND_GROW_MIN_WORD or word in TOOL_FIND_GROW_STOP:
            continue
        if word in vocab or tool_find_mod._stem(word) in vocab:
            continue
        if word not in out:
            out.append(word)
    return out


def tool_find_grow_propose(query: str, vocab=None, call=None, root=None):
    """
    Одно предложение строки таблицы для одного запроса, либо None.

    Слова-сироты запроса модель переводит на слова описи; каждая строка вида
    «сирота; слова» меряется на живой выдаче поиска — годится она, когда лучшее
    покрытие выросло хотя бы на `TOOL_FIND_GROW_GAIN` либо первым встал другой
    инструмент. Строки, выдачу не сдвинувшие, в предложение не входят.

    Args:
        query: слабый запрос.
        vocab: словарь описи; пусто — собрать самому.
        call: `call(system, prompt) -> str` вместо `gx10`.
        root: корень описи; пусто — обычные корни `tool_find`.

    Returns:
        {'query', 'before': {'coverage', 'top'}, 'after': {...}, 'lines': [str]} либо None:
        сирот нет, список слов пуст либо ни одна строка выдачу не сдвинула.

    ⚠ Боевой `tool_find_synonyms.txt` не пишется: мерки идут по временной копии файла,
    константа `TOOL_FIND_SYNONYMS_FILE` и кэш групп синонимов возвращаются в `finally`.
    """
    if vocab is None:
        vocab = tool_find_grow_vocab(root)
    orphans = tool_find_grow_orphans(query, vocab)
    hits = tool_find_mod.tool_find(query, limit=TOOL_FIND_GROW_TOP, root=root)
    words = _candidates(hits, vocab)
    if not orphans or not words:
        return None

    answers = _ask(call or _gx10, query, orphans, words)
    before = _rank(hits)
    lines = []
    for orphan in orphans:
        accepted = answers.get(orphan) or []
        if not accepted:
            continue
        line = '; '.join([orphan, *accepted])
        one = _measure(query, [line], root)
        if (one['coverage'] >= before['coverage'] + TOOL_FIND_GROW_GAIN
                or one['top'] != before['top']):
            lines.append(line)
    if not lines:
        return None
    return {'query': query, 'before': before, 'after': _measure(query, lines, root), 'lines': lines}


def tool_find_grow_text(proposals: list) -> str:
    """
    Список предложений для человека: запрос, покрытие до и после, новый первый инструмент.

    Args:
        proposals: предложения `tool_find_grow` или `tool_find_grow_propose`.

    Returns:
        Готовый к печати текст; в конце — напоминание, куда строки дописать руками.

    ⚠ Только печать: таблицу синонимов правит человек, этот модуль к файлу не прикасается.
    """
    out = []
    for one in proposals:
        before, after = one['before'], one['after']
        line = (f"«{one['query']}»  покрытие {before['coverage']:.0%} → {after['coverage']:.0%},"
                f" первым: {after['top'] or '—'}")
        if before['top'] != after['top']:
            line += f" (было {before['top'] or '—'})"
        out.append(line)
        out += [f'  + {item}' for item in one['lines']]
    out.append('')
    out.append(TOOL_FIND_GROW_HINT)
    return '\n'.join(out)


def _candidates(hits: list, vocab) -> list:
    """Слова подсказки модели: слова описи из имён и сводок верхних находок, не больше 300."""
    out = []
    for record in hits:
        words = str(record.get('name') or '').replace('_', ' ') + ' ' + str(record.get('summary') or '')
        for word in tool_find_mod._tokens(words):
            if word in vocab and word not in out:
                out.append(word)
            if len(out) >= TOOL_FIND_GROW_CAP:
                return out
    return out


def _ask(call, query: str, orphans: list, words: list) -> dict:
    """Опрос модели: {сирота: [слова]} — принятые слова только из подсунутого списка."""
    prompt = (f'Запрос: {query}\n'
              f'Слова запроса, которых нет в описи инструментов: {", ".join(orphans)}\n'
              f'Слова из описи: {", ".join(words)}\n'
              'Для каждого слова из первого списка подбери до четырёх слов из второго — те, '
              'что значат то же самое в контексте запроса. Брать можно только слова из второго '
              'списка; не подходит ни одно — пустой список. Ответь одним JSON вида '
              '{"слово": ["синоним", "..."]} без пояснений.')
    answer = _json_object(call(TOOL_FIND_GROW_SYSTEM, prompt))
    pool = set(words)
    out = {}
    for orphan in orphans:
        values = answer.get(orphan) or answer.get(orphan.title()) or []
        if isinstance(values, str):
            values = [values]
        picked = []
        for item in values if isinstance(values, list) else []:
            for word in tool_find_mod._tokens(str(item)):
                if word != orphan and word in pool and word not in picked:
                    picked.append(word)
        out[orphan] = picked[:TOOL_FIND_GROW_WORDS]
    return out


def _measure(query: str, lines: list, root) -> dict:
    """Выдача поиска с дописанными строками таблицы синонимов."""
    with _synonym_plus(lines):
        return _rank(tool_find_mod.tool_find(query, limit=TOOL_FIND_GROW_TOP, root=root))


def _rank(hits: list) -> dict:
    """Мерка выдачи: лучшее покрытие слов запроса и первый инструмент."""
    return {'coverage': max((hit.get('coverage', 0.0) for hit in hits), default=0.0),
            'top': _top_name(hits[0]) if hits else ''}


def _top_name(record: dict) -> str:
    """Как показать находку: функцию — именем, тему — путём файла."""
    if record.get('kind') == 'func':
        return str(record.get('name') or '')
    return str(record.get('where') or record.get('name') or '')


def _json_object(text) -> dict:
    """Первый {...} из ответа модели, в какой бы мишуре он ни был, — нет JSON, нет ответа."""
    text = str(text)
    left, right = text.find('{'), text.rfind('}')
    if left < 0 or right <= left:
        return {}
    try:
        parsed = json.loads(text[left:right + 1])
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


@contextlib.contextmanager
def _synonym_plus(lines: list):
    """
    Временная доводка таблицы синонимов: боевой файл не тронут, кэш групп на месте.

    Копия `TOOL_FIND_SYNONYMS_FILE` с дописанными строками ложится во временный
    каталог; на время мерки константа модуля указывает в копию, а кэш
    `_synonym_groups` — он читает файл один раз — сбрасывается. Обратная дорога
    в `finally`: константа на место, кэш сброшен, чтобы никто не понюхал группу
    из уже удалённого файла.
    """
    original = tool_find_mod.TOOL_FIND_SYNONYMS_FILE
    with tempfile.TemporaryDirectory(prefix='tool_find_grow_') as folder:
        patched = Path(folder) / 'tool_find_synonyms.txt'
        try:
            base = Path(original).read_text(encoding='utf-8')
        except OSError:
            base = ''
        patched.write_text('\n'.join([base.rstrip('\n'), *lines, '']), encoding='utf-8')
        tool_find_mod.TOOL_FIND_SYNONYMS_FILE = patched
        tool_find_mod._synonym_groups.cache_clear()
        try:
            yield patched
        finally:
            tool_find_mod.TOOL_FIND_SYNONYMS_FILE = original
            tool_find_mod._synonym_groups.cache_clear()


def _gx10(system: str, prompt: str) -> str:
    """Один вопрос локальной модели `gx10`; та же команда, что человек печатает в терминале."""
    done = subprocess.run(
        [TOOL_FIND_GROW_LLM, '-s', system, '-t', '800', '--temp', '0.2', prompt],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TOOL_FIND_GROW_TIMEOUT)
    if done.returncode != 0:
        raise RuntimeError(f'{TOOL_FIND_GROW_LLM} ({done.returncode}): {done.stderr.strip()[:200]}')
    return done.stdout


def _main(argv=None) -> int:
    """CLI: `python -m tool_.tool_find_grow [--days N] [--limit N] [--query "..."]`."""
    ap = argparse.ArgumentParser(
        prog='python -m tool_.tool_find_grow',
        description='Предложения строк в таблицу синонимов по слабым запросам журнала; '
                    'файл таблицы не правится.')
    ap.add_argument('--days', type=int, default=0, help='окно журнала в днях; 0 — весь журнал')
    ap.add_argument('--limit', type=int, default=TOOL_FIND_GROW_LIMIT,
                    help=f'максимум слабых запросов за прогон (по умолчанию {TOOL_FIND_GROW_LIMIT})')
    ap.add_argument('--query', default='', help='рассмотреть один запрос, не заглядывая в журнал')
    args = ap.parse_args(argv)

    if args.query:
        proposals = [one for one in [tool_find_grow_propose(args.query)] if one]
    else:
        proposals = tool_find_grow(days=args.days, limit=args.limit)
    if not proposals:
        print('Предложений нет: либо слабых запросов нет, либо строки не сдвигают выдачу.')
        return 0
    print(tool_find_grow_text(proposals))
    return 0


if __name__ == '__main__':
    sys.exit(_main())
