"""Тесты tests_order: разбор прогона на «винить правку» и «жертвы порядка» — без сети.

Настоящий pytest не запускается: subprocess.run подменен, команды собираются и
считаются фейком. Живой запуск изолированного узла — это уже интеграция, ей тут
не место.
"""
import sys
import types

import pytest

import tests_.tests_order as order
from tests_.tests_order import TESTS_ORDER_FAILED_RE


# ————— разбор вывода —————


def test_failed_re_grabs_only_full_nodeids():
    """Нужны строки FAILED с узлом `файл::тест`; прочерк и отступ — не они."""
    report = (
        'FAILED a_test.py::test_one - assert False\n'
        'passed, FAILED without nodeid\n'      # нет «::» — не узел
        '   FAILED b_test.py::test_two\n'      # с отступом — не начало строки
        'FAILED c_test.py::test_three\n'
    )

    assert TESTS_ORDER_FAILED_RE.findall(report) == ['a_test.py::test_one', 'c_test.py::test_three']


def test_order_raises_when_nothing_failed():
    """Прогон без FAILED разбирать нечего — честный RuntimeError, не пустой список."""
    with pytest.raises(RuntimeError, match='FAILED'):
        order.tests_order('10 passed in 1.20s')


# ————— перезапуск по одному —————


def test_order_reruns_each_failed_node_isolated(monkeypatch):
    """Каждый упавший узел — своим pytest-ом, тихо и без кэша, тем же интерпретатором."""
    runs: list = []
    monkeypatch.setattr(order.subprocess, 'run', _fake_run(runs, green=('b_test.py::test_beta',)))

    rows = order.tests_order('FAILED a_test.py::test_alpha - boom\nFAILED b_test.py::test_beta - boom\n')

    assert rows == [
        {'nodeid': 'a_test.py::test_alpha', 'alone_ok': False},
        {'nodeid': 'b_test.py::test_beta', 'alone_ok': True},
    ]
    assert [cmd[0] for cmd, _ in runs] == [sys.executable, sys.executable]
    assert runs[0][0][1:4] == ['-m', 'pytest', 'a_test.py::test_alpha']
    assert '-q' in runs[0][0] and 'no:cacheprovider' in runs[0][0]
    assert runs[0][1]['text'] is True and runs[0][1]['timeout'] == 300


def test_order_dedups_repeated_nodes_keeps_order(monkeypatch):
    """Тот же узел из двух строк — один перезапуск; порядок — по первому появлению."""
    runs: list = []
    monkeypatch.setattr(order.subprocess, 'run', _fake_run(runs, green=()))

    rows = order.tests_order('FAILED x_test.py::test_second\nFAILED y_test.py::test_first\n'
                       'FAILED x_test.py::test_second\n')

    assert [r['nodeid'] for r in rows] == ['x_test.py::test_second', 'y_test.py::test_first']
    assert len(runs) == 2


def test_order_passes_extra_marks(monkeypatch):
    """Дополнительные аргументы (например `-m chat`) доезжают до изолированного запуска."""
    runs: list = []
    monkeypatch.setattr(order.subprocess, 'run', _fake_run(runs, green=()))

    order.tests_order('FAILED a_test.py::test_one\n', extra=('-m', 'chat'))

    cmd = runs[0][0]
    assert cmd[cmd.index('no:cacheprovider') + 1:] == ['-m', 'chat']


# ————— отчёт словами —————


def test_format_puts_blame_first_and_victims_second():
    """Сначала виновники правки, потом жертвы порядка — списки не перепутать."""
    text = order.tests_order_format([
        {'nodeid': 'b_test.py::test_victim', 'alone_ok': True},
        {'nodeid': 'a_test.py::test_blame', 'alone_ok': False},
    ])

    assert 'валятся и в одиночку' in text
    assert text.index('a_test.py::test_blame') < text.index('один зелёный') < text.index('b_test.py::test_victim')


def test_format_says_edit_is_clean_when_alone_green():
    """Все зелёные в одиночку — правка чиста, и это первая строка отчёта."""
    text = order.tests_order_format([{'nodeid': 'x::t', 'alone_ok': True}])

    assert text.splitlines()[0] == 'одиночных провалов нет, правка чиста'
    assert 'один зелёный' in text and '   x::t' in text


def test_format_says_no_order_victims_when_all_blamed():
    """Все валятся и в одиночку — жертв порядка нет, второго списка нет."""
    text = order.tests_order_format([{'nodeid': 'x::t', 'alone_ok': False}])

    assert 'валятся и в одиночку' in text
    assert 'жертв порядка нет' in text
    assert '   x::t' in text


def test_format_empty_rows_says_both_nothing():
    """Ни виновников, ни жертв — обе правдивые строки на месте."""
    text = order.tests_order_format([])

    assert 'одиночных провалов нет' in text
    assert 'жертв порядка нет' in text


# ————— служебное —————


def _fake_run(runs, green):
    """Запись вызовов subprocess.run: зелёны только узлы из `green`."""
    def run(cmd, **kwargs):
        runs.append((cmd, kwargs))
        return types.SimpleNamespace(returncode=0 if cmd[3] in green else 1)

    return run
