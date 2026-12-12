"""`clacoto_decouple_test`: clacoto не знает про конкретный плагин-надстройку — ни строкой импорта.

Правило разделения: зависимость только в одну сторону — плагин-надстройка (свой репозиторий,
свой маркетплейс, `harness/` с модулями `claude_session_ext_*`/`claude_hook_ext_*`) импортит
clacoto, обратно нельзя никогда. Тест сторожит это статически: обходит `*.py` репозитория
(кроме `__pycache__` и `.claude` — там чужие импорты законны) и в разобранном AST ищет любые
ссылки на чужие этажи: пакеты `dsh_`, `claude_dsh`, модули `*_ext_dsh` — в `import`,
`from ... import` и в строках `importlib.import_module`/`__import__`. Строки поиска —
по началу имени, чтобы `dsh_board` внутри `dsh_.` не прятался в составных путях.
"""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent
# Этажи чужого плагина: пакет-префикс и суффикс модулей расширения.
DECUPLE_PACKAGES = ('dsh_', 'claude_dsh')
DECUPLE_SUFFIX = '_ext_dsh'
# Где искать имя модуля в вызове: прямой зов и возврат имени из функции.
DECUPLE_IMPORT_FNS = ('import_module', '__import__')


def _py_files():
    """`*.py` репозитория, кроме служебных каталогов."""
    for path in sorted(REPO.rglob('*.py')):
        rel = path.relative_to(REPO)
        if '__pycache__' in rel.parts or '.claude' in rel.parts:
            continue
        yield path


def _module_name(node) -> str:
    """Имя модуля из `Import`/`ImportFrom` — с точками, как его найдёт импортёр."""
    if isinstance(node, ast.Import):
        return ' '.join(a.name for a in node.names)
    if isinstance(node, ast.ImportFrom):
        return node.module or ''
    return ''


def _first_arg_name(call: ast.Call):
    """Первый аргумент-строка зова (имя модуля в `import_module('dsh_.x')`)."""
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def _imports_of(tree: ast.AST):
    """Имена модулей, которые зовёт этот код: через `import` и через функции-зовы."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield _module_name(node)
        elif isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, 'attr', None) or getattr(func, 'id', None)
            if name in DECUPLE_IMPORT_FNS:
                module = _first_arg_name(node)
                if module:
                    yield module


def _is_foreign(module: str) -> bool:
    """Имя относится к чужому этажу: пакет `dsh_`/`claude_dsh` или модуль `*_ext_dsh`."""
    parts = module.split('.')
    head = parts[0]
    tail = parts[-1]
    return head in DECUPLE_PACKAGES or head.endswith(DECUPLE_SUFFIX) or tail.endswith(DECUPLE_SUFFIX)


def test_generic_tree_imports_nothing_from_plugin():
    """Ни один `*.py` вне плагина не импортит `dsh_`, `claude_dsh`, `*_ext_dsh`."""
    offenders = []

    for path in _py_files():
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):                # не наш файл — не судим
            continue

        offenders += [f'{path.relative_to(REPO)}: {module}'
                      for module in _imports_of(tree) if _is_foreign(module)]

    assert offenders == []


def test_guard_sees_a_real_offender(tmp_path):
    """Сам страж живой: подставный импорт чужого пакета находится и называется."""
    sample = ('import dsh_.dsh_board\n'
              'from claude_dsh import gate\n'
              'importlib.import_module("claude_session_ext_dsh")\n')
    offenders = [module for module in _imports_of(ast.parse(sample)) if _is_foreign(module)]
    assert offenders == ['dsh_.dsh_board', 'claude_dsh', 'claude_session_ext_dsh']
