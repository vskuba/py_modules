"""Проверки `code_move`: переезд определения целиком, швы, кросс-файл, ошибки."""
import ast
import textwrap
from pathlib import Path

import pytest

from code_.code_move import code_move, code_move_diff

A_TEXT = '''\
    """Doc a."""


    # Шапка переезжаемого
    @cache
    def _mover(x):
        return x * FACTOR


    FACTOR = 2


    def anchor(a):
        return a
'''

B_TEXT = '''\
    """Doc b."""
    import os


    def host(h):
        return h
'''

MOVED_BLOCK = '# Шапка переезжаемого\n@cache\ndef _mover(x):\n    return x * FACTOR'


def test_same_file_after_anchor_exact_text(tmp_path):
    path = _file(tmp_path, 'a.py', A_TEXT)

    res = code_move(path, '_mover', after='anchor')

    assert res['files'] == {str(path): (
        '"""Doc a."""\n\n\nFACTOR = 2\n\n\ndef anchor(a):\n    return a\n\n\n'
        + MOVED_BLOCK + '\n')}
    assert not res['needs'] and not res['added_imports']


def test_before_anchor_lands_above_the_block(tmp_path):
    path = _file(tmp_path, 'a.py', A_TEXT)

    res = code_move(path, 'FACTOR', before='anchor')

    body = res['files'][str(path)]
    assert body.index('def anchor') > body.index('FACTOR = 2')
    assert '\n\n\n\n' not in body
    ast.parse(body)


def test_constant_moves_by_name(tmp_path):
    path = _file(tmp_path, 'a.py', A_TEXT)

    res = code_move(path, 'FACTOR', after='anchor')

    body = res['files'][str(path)]
    assert body.endswith('def anchor(a):\n    return a\n\n\nFACTOR = 2\n')
    ast.parse(body)


def test_cross_file_report_lists_needs_and_import(tmp_path, monkeypatch):
    # путь для `from ... import` строится из частей файла — зовём из корня, как CLI
    monkeypatch.chdir(tmp_path)
    _file(tmp_path, 'a.py', A_TEXT)
    _file(tmp_path, 'b.py', B_TEXT)

    res = code_move('a.py', '_mover', to='b.py', after='host')

    assert res['needs'] == ['FACTOR']                      # приёмник его не знает
    assert res['added_imports'] == ['from a import _mover']
    assert res['origin'] == 'a.py' and res['dest'] == 'b.py'
    for body in res['files'].values():
        ast.parse(body)


def test_cross_file_moves_the_block_and_removes_it_from_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _file(tmp_path, 'a.py', A_TEXT)
    _file(tmp_path, 'b.py', B_TEXT)

    res = code_move('a.py', '_mover', to='b.py', after='host')
    dest_body = res['files']['b.py']

    assert MOVED_BLOCK in dest_body
    assert 'def host' in dest_body                        # к месту прицепили
    assert 'from a import _mover' in dest_body
    assert MOVED_BLOCK not in res['files']['a.py']
    assert 'FACTOR = 2' in res['files']['a.py']           # источник на месте


def test_apply_writes_dry_run_keeps_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a, b = _file(tmp_path, 'a.py', A_TEXT), _file(tmp_path, 'b.py', B_TEXT)

    code_move('a.py', '_mover', to='b.py', after='host')  # по умолчанию только чертёж
    assert a.read_text(encoding='utf-8') == textwrap.dedent(A_TEXT).lstrip()
    assert b.read_text(encoding='utf-8') == textwrap.dedent(B_TEXT).lstrip()

    code_move('a.py', '_mover', to='b.py', after='host', apply=True)
    assert MOVED_BLOCK not in a.read_text(encoding='utf-8')
    assert MOVED_BLOCK in b.read_text(encoding='utf-8')


def test_diff_shows_both_sides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _file(tmp_path, 'a.py', A_TEXT)
    _file(tmp_path, 'b.py', B_TEXT)

    res = code_move('a.py', '_mover', to='b.py', after='host')

    diff = code_move_diff(res)
    assert '-def _mover' in diff and '+def _mover' in diff


@pytest.mark.parametrize('kw, message', [
    ({'after': 'anchor', 'before': 'FACTOR'}, 'нужен ровно один указатель'),
    ({}, 'нужен ровно один указатель'),
    ({'after': 'ghost'}, 'нет такого определения'),
])
def test_bad_pointers_raise(tmp_path, kw, message):
    a = _file(tmp_path, 'a.py', A_TEXT)

    with pytest.raises(RuntimeError, match=message):
        code_move(a, '_mover', **kw)


def test_missing_files_raise(tmp_path):
    _file(tmp_path, 'a.py', A_TEXT)

    with pytest.raises(RuntimeError, match='нет файла'):
        code_move(tmp_path / 'nope.py', '_mover', after='anchor')
    with pytest.raises(RuntimeError, match='нет приёмника'):
        code_move(tmp_path / 'a.py', '_mover', to=str(tmp_path / 'ghost.py'), after='anchor')


# ── детали реализации ──


def _file(root, name: str, code: str):
    path = root / name
    path.write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
    return path
