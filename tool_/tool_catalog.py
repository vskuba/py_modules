"""
Опись общего слоя: что здесь вообще есть — публичные функции и темы документации.

Реестра и точки входа у py_modules нет, соседний namespace не виден, пока в него не
заглянешь. Опись собирается **на лету** обходом дерева: индекса на диске не существует,
поэтому устаревать нечему — переименованная вчера функция видна сегодня же.

Две половины описи отвечают на разные вопросы. Функция говорит «чем это делают»
(`uvicorn_panel_request`), тема из `docs/readme.md` — «как это устроено и обо что уже
спотыкались». Ищут обычно второе, а зовут первое, поэтому в описи лежат обе.

Метка `[CLI]` считается по функции, а не по модулю: функция достижима из CLI модуля —
вызвана (прямо или через помощников) из блока `__main__`, либо названа так же, как одна
из объявленных подкоманд. Модуль с `__main__`, но без вызова функции эту метку не даёт.
"""
import ast
import re
import sys

from pathlib import Path

# Файл запускают и путём (`python3 py_modules/tool_/tool_catalog.py`). Тогда первым в путях
# лежит каталог файла, и соседний namespace (`file_`) не находится вовсе.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from file_.file_walk import file_walk

TOOL_CATALOG_ROOT = Path(__file__).resolve().parents[1]
TOOL_CATALOG_TOPICS = 'docs/readme.md'

# Строка таблицы «Состав» в индексе документации: | `имя.md` | описание |
TOOL_CATALOG_TOPIC_ROW = re.compile(r'^\|\s*`([\w./-]+\.md)`\s*\|\s*(.+?)\s*\|\s*$')

# Строка докстринга «Ищут словами: а; б; в» — как человек формулирует задачу.
# В выдаче строка не показывается: она индексируется `tool_find` под большим весом.
TOOL_CATALOG_SEARCH_ROW = re.compile(r'^\s*Ищут словами:\s*(.+?)\s*\.?\s*$')

# Подкоманд, показываемых у находки, чьё имя не совпало ни с одной: дальше — «+N».
TOOL_CATALOG_SUBS_SHOWN = 6


def tool_catalog(root=None) -> list[dict]:
    """Опись библиотеки одним списком — публичные функции и темы документации.

    Args:
        root: корень py_modules; пусто — тот, в котором лежит этот файл.

    Returns:
        list[dict]: записи с полями `kind` (`func` или `topic`), `where` (путь от
        корня), `name`, `summary` (первая строка докстринга либо строка индекса),
        `text` (докстринг целиком — для поиска по мелочи), `search` (фразы из строки
        «Ищут словами: …» — как задачу формулируют живыми словами), `cli` (функцию
        исполняет CLI модуля: она вызвана из `__main__` или названа, как объявленная
        подкоманда), `subs` (объявленные подкоманды модуля), `line`.

    ⚠ Обход разбирает синтаксическое дерево, а не импортирует модули: тяжёлые
    зависимости не поднимаются и код файлов не исполняется. Цена — видны только
    функции **уровня модуля**; методы классов в опись не попадают.

    ⚠ Файл с синтаксической ошибкой молча пропускается: опись — вспомогательная
    вещь и падать из-за чужой недописанной правки не должна.

    ⚠ В опись попадают только **обычные** файлы: ссылку на устройство или fifo
    (`zero.py -> /dev/zero`) читали бы до конца памяти, а не до конца файла.
    """
    base = Path(root) if root else TOOL_CATALOG_ROOT
    return _functions(base) + _topics(base)


def tool_catalog_subcommand(where: str, name: str, subs) -> str:
    """Объявленная подкоманда с тем же именем, что у функции, или '' если такой нет.

    Функции в этом слое называют по модулю (`code_rules`, §7), поэтому и argparse
    зовёт их тем же именем, только с `-` вместо `_`: `jira_api_issue_text` →
    `issue-text`. Если команда названа иначе (`branches` для `jira_api_issue_branches`)
    — '': её ловит граф вызовов из блока `__main__`.

    Args:
        where: путь модуля от корня, `jira_/jira_api.py`.
        name: имя функции, `jira_api_issue_text`.
        subs: объявленные подкоманды модуля (поле `subs` записи).

    Returns:
        str: имя подкоманды из `subs` либо ''.
    """
    stem = Path(where).stem.rstrip('_')  # `font_/font_.py`: префикс — `font_`, не `font__`
    forms = {name.replace('-', '_')}
    if stem and name.startswith(stem + '_'):
        forms.add(name[len(stem) + 1:].replace('-', '_'))
    return next((sub for sub in subs if sub.replace('-', '_') in forms), '')


def tool_catalog_cli_mark(record: dict) -> str:
    """Метка `[CLI]` для печати: с точным именем команды либо со словарём модуля.

    `[CLI]` означает «запуск CLI модуля исполняет эту функцию». Когда функция названа
    как команда — показывают её имя (`[CLI: issue-text]`); когда до неё доезжают
    чужой командой (помощник, команда с другим именем) — подкоманды модуля, чтобы
    метка не выглядела приглашением угадывать имя.

    Args:
        record: запись описи (`func`; поля `cli` и `subs`).

    Returns:
        str: суффикс строки — `'  [CLI: issue-text]'`, `'  [CLI]'` либо ''.
    """
    if not record.get('cli'):
        return ''

    subs = record.get('subs') or ()
    if not subs:
        return '  [CLI]'

    own = tool_catalog_subcommand(record['where'], record['name'], subs)
    if own:
        return f'  [CLI: {own}]'

    extra = len(subs) - TOOL_CATALOG_SUBS_SHOWN
    return '  [CLI: ' + ', '.join(subs[:TOOL_CATALOG_SUBS_SHOWN]) + \
        (f' +{extra}' if extra > 0 else '') + ']'


def _functions(base: Path) -> list[dict]:
    """Публичные функции уровня модуля со всех `*.py` под корнем."""
    out = []

    for path in file_walk(base, ('.py',)):
        if not path.is_file():  # symlink на /dev/zero или fifo: чтение не кончается
            continue
        try:
            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source)
        except (SyntaxError, UnicodeDecodeError, OSError, MemoryError):
            continue

        where = path.relative_to(base).as_posix()
        guard, subs, called = _cli_map(tree)

        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith('_'):
                continue

            doc = (ast.get_docstring(node) or '').strip()
            # «Доступна из CLI» — не «у модуля есть __main__»: функция либо доезжается
            # из блока `__main__`, либо названа так же, как объявленная подкоманда.
            cli = guard and (node.name in called
                             or bool(tool_catalog_subcommand(where, node.name, subs)))
            out.append({
                'kind': 'func',
                'where': where,
                'name': node.name,
                'summary': _summary(doc),
                'text': doc,
                'search': _search(doc),
                'cli': cli,
                'subs': subs,
                'line': node.lineno,
            })

    return out


def _topics(base: Path) -> list[dict]:
    """Темы документации — строки таблицы «Состав» из индекса `docs/readme.md`."""
    index = base / TOOL_CATALOG_TOPICS
    try:
        lines = index.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []

    out = []
    for number, line in enumerate(lines, 1):
        found = TOOL_CATALOG_TOPIC_ROW.match(line)
        if not found:
            continue

        name, about = found.group(1), found.group(2)
        # Заголовок таблицы («| Файл | Содержимое |») под шаблон не подходит,
        # а разделительная строка — подходит только в виде пустого имени.
        if not name.endswith('.md'):
            continue

        out.append({
            'kind': 'topic',
            'where': f'docs/{name}',
            'name': name[:-3],
            'summary': about,
            'text': about,
            'search': '',
            'cli': False,
            'subs': (),
            'line': number,
        })

    return out


def _main() -> None:
    """CLI: `python -m tool_.tool_catalog [--kind func|topic] [--json]`."""
    import argparse
    import json

    ap = argparse.ArgumentParser(
        description='Опись общего слоя: публичные функции и темы документации. '
                    'Собирается обходом дерева, индекса на диске нет.')
    ap.add_argument('--kind', default='', choices=['', 'func', 'topic'],
                    help='только функции или только темы')
    ap.add_argument('--namespace', default='',
                    help='только этот namespace (`adb_`, `image_`)')
    ap.add_argument('--cli', action='store_true',
                    help='только то, что исполняет CLI модуля')
    ap.add_argument('--json', action='store_true', help='машинный вывод')
    ns = ap.parse_args()

    rows = [r for r in tool_catalog()
            if (not ns.kind or r['kind'] == ns.kind)
            and (not ns.namespace or r['where'].split('/')[0] == ns.namespace)
            and (not ns.cli or r['cli'])]
    if ns.json:
        print(json.dumps(rows, ensure_ascii=False))
        return
    for r in rows:
        mark = '🔧' if r['kind'] == 'func' else '📄'
        print(f"{mark} {r['where']}:{r['name']}{tool_catalog_cli_mark(r)}")
        if r['summary']:
            print(f"      {r['summary']}")
    print(f'\nвсего: {len(rows)}')


def _search(doc: str) -> str:
    """Фразы из строк «Ищут словами: а; б; в» — как человек формулирует задачу.

    Строка может стоять в любой части докстринга и продолжаться следующими
    строками до пустой — так фразы не распишешь в `Args` и не собьёшь переносом.
    В `summary` не попадает, потому что `summary` берёт первую строку. Пусто —
    такой строки в докстринге нет.
    """
    lines = doc.splitlines()
    for number, line in enumerate(lines):
        found = TOOL_CATALOG_SEARCH_ROW.match(line)
        if not found:
            continue

        phrases = [found.group(1)]
        for tail in lines[number + 1:]:
            if not tail.strip() or tail.rstrip().endswith(':'):
                break
            phrases.append(tail.strip())

        return '; '.join(phrases).rstrip('.')

    return ''


def _summary(doc: str) -> str:
    """Первая строка докстринга — та, что отвечает «зачем звать» (code_rules, §7.1)."""
    if not doc:
        return ''

    first = doc.split('\n', 1)[0].strip()
    # Докстринг, начатый с новой строки после кавычек: первая строка пустая.
    if not first:
        rest = doc.strip().split('\n', 1)
        first = rest[0].strip() if rest else ''

    return first


def _cli_map(tree: ast.Module) -> tuple:
    """CLI модуля: есть ли сторож `__main__`, какие подкоманды объявлены, кто доезжается.

    Доезжается — значит вызывается из блока `if __name__ == '__main__'` прямо или через
    помощников (в т. ч. приватных), транзитивно по функциям уровня модуля. Имена,
    которые argparse собирает на лету (`getattr`), обходу не видны — их ловит
    `tool_catalog_subcommand` по имени.
    """
    funcs = {node.name: node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    subs: list[str] = []
    guard = False
    seeds: set[str] = set()

    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'add_parser' and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            subs.append(node.args[0].value)
        if isinstance(node, ast.If) and _main_guard(node.test):
            guard = True
            seeds |= _loads(node)

    called: set[str] = set()
    stack = [name for name in seeds if name in funcs]
    while stack:
        name = stack.pop()
        if name in called:
            continue
        called.add(name)
        stack += [item for item in _loads(funcs[name])
                  if item in funcs and item not in called]

    return guard, tuple(sorted(set(subs))), called


def _main_guard(test: ast.expr) -> bool:
    """Сторож `if __name__ == '__main__':` — в любом порядке операндов и кавычек."""
    return (isinstance(test, ast.Compare)
            and any(isinstance(c, ast.Constant) and c.value == '__main__'
                    for c in [test.left, *test.comparators]))


def _loads(node) -> set[str]:
    """Имена, которые поддерево использует: вызовы, `func=…` в add_parser, ссылки на функции."""
    return {item.id for item in ast.walk(node) if isinstance(item, ast.Name)
            and isinstance(item.ctx, ast.Load)}


if __name__ == '__main__':
    _main()
