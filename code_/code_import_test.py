"""Проверки `code_import`: имена без чтения, источники, оговорки и `# noqa`."""
import textwrap

import pytest

from code_.code_import import code_import, code_import_format


def test_plain_import_without_use_flagged(tmp_path):
    path = _file(tmp_path, 'a.py', "import os\n")
    _file(tmp_path, 'b.py', "import os\n\n\ndef go():\n    return os.sep\n")

    found = code_import(tmp_path)

    # судит каждый файл сам за себя: в a.py импорта нет ни одного чтения
    assert [(one['file'], one['line'], one['name'], one['source']) for one in found] == \
        [(str(path), 1, 'os', 'os')]


def test_dotted_and_alias_judge_the_binding(tmp_path):
    _file(tmp_path, 'a.py', '''
        import a.b.c
        import numpy as np


        def go():
            return np.array([1])
    ''')

    found = code_import(tmp_path)

    # судят имя, которое связывает импорт: `a`, а не `a.b.c`; у `as` — новое.
    assert [(one['name'], one['source']) for one in found] == [('a', 'a.b.c')]


def test_from_imports_compose_the_source(tmp_path):
    _file(tmp_path, 'rel.py', '''
        from . import x
        from .mod import y
        from a.b import c
    ''')

    found = code_import(tmp_path)

    assert [(one['name'], one['source']) for one in found] == [
        ('x', '.x'), ('y', '.mod.y'), ('c', 'a.b.c')]


def test_future_star_and_package_lines_left_alone(tmp_path):
    _file(tmp_path, 'pkg/__init__.py', "from .x import y\n")
    _file(tmp_path, 'a.py', '''
        from __future__ import annotations
        from os import *
    ''')

    # `__init__.py` — слой переэкспорта: его строки не судятся вовсе.
    assert code_import(tmp_path) == []


def test___all__counts_as_read(tmp_path):
    _file(tmp_path, 'a.py', "from .x import y\n\n__all__ = ['y']\n")

    assert code_import(tmp_path) == []


def test_noqa_mark_saves_the_import(tmp_path):
    _file(tmp_path, 'a.py', "import os  # noqa\n")

    assert code_import(tmp_path) == []


def test_broken_file_silent(tmp_path):
    (tmp_path / 'broken.py').write_text('def (:\n', encoding='utf-8')

    assert code_import(tmp_path) == []


def test_try_except_pair_alive_when_name_read(tmp_path):
    _file(tmp_path, 'a.py', '''
        try:
            import ujson as json
        except ImportError:
            json = None


        def go():
            return json.dumps({})
    ''')

    assert code_import(tmp_path) == []


@pytest.mark.xfail(strict=True, reason='BUG: присваивание в except-ветке (`x = None`) '
                                       'попадает в чтение имени — обещание докстринга '
                                       '«не читают — умирают оба» не держится: мёртвый '
                                       'импорт не сообщается')
def test_try_except_pair_dead_when_name_never_read(tmp_path):
    _file(tmp_path, 'a.py', '''
        try:
            import ujson as json
        except ImportError:
            json = None
    ''')

    found = code_import(tmp_path)

    assert [(one['name'], one['source']) for one in found] == [('json', 'ujson')]


def test_format_sums_up_candidates():
    assert code_import_format([]) == 'Мёртвых импортов не нашлось.'

    report = code_import_format([{'file': 'a/b.py', 'line': 3, 'name': 'os',
                                  'source': 'os.path'}])

    assert 'Кандидатов: 1.' in report
    assert '3' in report and 'os' in report and 'os.path' in report
    assert '# noqa' in report


# ── детали реализации ──

def _file(root, name: str, code: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
    return path
