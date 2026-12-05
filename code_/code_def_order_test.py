"""Проверки `code_def_order`: приватные ниже публичных, `__main__` последним."""
import textwrap

import pytest

from code_.code_def_order import (CODE_DEF_ORDER_MAIN_LATE,
                                  CODE_DEF_ORDER_PUBLIC_LATE,
                                  code_def_order, code_def_order_format)


def test_public_after_private_def_is_flagged(tmp_path):
    _file(tmp_path, 'mod.py', '''
        def _helper():
            return 1


        def public_one():
            return 2
    ''')

    found = code_def_order(tmp_path)

    assert [(one['name'], one['kind'], one['after'], one['scope']) for one in found] == \
        [('public_one', CODE_DEF_ORDER_PUBLIC_LATE, '_helper', 'module')]
    assert found[0]['line'] == 5 and found[0]['after_line'] == 1


def test_header_constant_does_not_open_private_section(tmp_path):
    _file(tmp_path, 'mod.py', '''
        _LIMIT = 5


        def public_one():
            return _LIMIT
    ''')

    assert code_def_order(tmp_path) == []


def test_public_constant_after_private_def_is_flagged(tmp_path):
    _file(tmp_path, 'mod.py', '''
        def _helper():
            return 1


        PUBLIC = 2
    ''')

    found = code_def_order(tmp_path)

    assert [(one['name'], one['after']) for one in found] == [('PUBLIC', '_helper')]


def test_class_body_is_checked_own_scope(tmp_path):
    _file(tmp_path, 'mod.py', '''
        class Box:
            def __init__(self):
                return None


            def _priv(self):
                return 1


            def go(self):
                return 2
    ''')

    found = code_def_order(tmp_path)

    # дундер секцию не открывает; флаг один — метод `go`, уровень `Box`.
    assert [(one['name'], one['after'], one['scope']) for one in found] == \
        [('go', '_priv', 'Box')]


def test_nested_functions_are_left_alone(tmp_path):
    _file(tmp_path, 'mod.py', '''
        def _helper():
            return 1


        def public_one():
            def inner():
                return 1
            return inner
    ''')

    found = code_def_order(tmp_path)

    assert [one['name'] for one in found] == ['public_one']


def test_main_guard_must_be_last(tmp_path):
    _file(tmp_path, 'clean.py', '''
        def go():
            return 1


        if __name__ == '__main__':
            go()
    ''')
    _file(tmp_path, 'trailing.py', '''
        def go():
            return 1


        if __name__ == '__main__':
            go()


        def tail():
            return 2
    ''')

    assert code_def_order(tmp_path / 'clean.py') == []

    found = code_def_order(tmp_path / 'trailing.py')

    assert [(one['name'], one['kind'], one['after']) for one in found] == \
        [('__main__', CODE_DEF_ORDER_MAIN_LATE, 'tail')]


def test_broken_file_silent_missing_path_raises(tmp_path):
    (tmp_path / 'broken.py').write_text('def (:\n', encoding='utf-8')

    assert code_def_order(tmp_path) == []
    with pytest.raises(RuntimeError, match='нет такого пути'):
        code_def_order(tmp_path / 'nope')


def test_format_shows_first_hit_then_every_one():
    found = [{'file': '/x/two.py', 'line': 5, 'name': 'PUBLIC', 'kind': CODE_DEF_ORDER_PUBLIC_LATE,
              'after': '_p', 'after_line': 1, 'scope': 'module'},
             {'file': '/x/two.py', 'line': 8, 'name': 'other', 'kind': CODE_DEF_ORDER_PUBLIC_LATE,
              'after': '_p', 'after_line': 1, 'scope': 'Box'}]

    assert code_def_order_format([]) == 'порядок верный: приватные ниже публичных'

    short = code_def_order_format(found)
    assert 'PUBLIC (стр. 5) — публичное после приватного _p (стр. 1)' in short
    assert 'other (стр. 8)' not in short                 # по первому на файл
    assert 'файлов с нарушениями: 1' in short

    full = code_def_order_format(found, full=True)
    assert 'other (стр. 8) в классе Box' in full


# ── детали реализации ──

def _file(root, name: str, code: str) -> None:
    (root / name).write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
