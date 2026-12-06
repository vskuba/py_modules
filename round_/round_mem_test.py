"""Тесты `round_mem`: темп в словаре процесса — первый заход, срок, составной ключ.

Никаких подмен, кроме часов: модуль и есть две строки чистого сравнения. Проверяем
решения, а не синтаксис: пустой ключ всегда «пора», отметка до дела держит темп,
составной ключ одного занятия не съедает темп соседнего.
"""

# импорт `round_` спотыкается о соседний `round_.py`, когда pytest выставляет каталог
# в `sys.path`; разворачиваем пути так же, как делает `mysql_/mysql__test.py`.
import sys
from pathlib import Path

_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import time

from round_.round_mem import round_mem_due, round_mem_mark


# ————— первый заход и срок —————


def test_unknown_key_is_always_due():
    """Ключа нет — заходов не было: первый всегда «пора», при любом сроке."""
    assert round_mem_due({}, 'letter', 3600) is True
    assert round_mem_due({}, None, 999) is True          # ключом бывает и None


def test_fresh_mark_holds_the_tempo():
    """Отмечен только что — темп держится, повторному заходу не пройти."""
    mem = {}
    round_mem_mark(mem, 'letter')

    assert round_mem_due(mem, 'letter', 60) is False


def test_expired_term_is_due_again():
    """Отметка старше срока — снова пора; срок читается из того же словаря."""
    mem = {'feed': time.time() - 61}

    assert round_mem_due(mem, 'feed', 60) is True


def test_term_boundary_counts_as_due():
    """Ровно `every` — уже пора: сравнение `>=`, иначе круг врал бы на целый тик."""
    mem = {'feed': time.time() - 60.0}

    assert round_mem_due(mem, 'feed', 60) is True


def test_remark_moves_the_deadline():
    """Отметка ставится до дела и отсчитывает срок от себя, а не от прошлого раза."""
    mem = {'feed': time.time() - 65}                # срок в 60 уже истёк
    assert round_mem_due(mem, 'feed', 60) is True

    round_mem_mark(mem, 'feed')                     # отметка до дела —
    assert round_mem_due(mem, 'feed', 60) is False  # и срок поехал от неё заново


# ————— нулевой и отсутствующий срок —————


def test_zero_term_is_always_due():
    """Срок 0 (и `None`, и строка `'0'`) — темпа нет: пущем каждым тиком."""
    mem = {'a': time.time()}

    assert round_mem_due(mem, 'a', 0) is True
    assert round_mem_due(mem, 'a', None) is True
    assert round_mem_due(mem, 'a', '0') is True


# ————— ключ: составной и независимый —————


def test_composite_keys_keep_separate_tempos():
    """Пара `(сайт, занятие)` — свой темп у каждого занятия: быстрое не съедает медленное."""
    mem = {}
    round_mem_mark(mem, ('site-a', 'fast'))

    assert round_mem_due(mem, ('site-a', 'fast'), 60) is False
    assert round_mem_due(mem, ('site-a', 'slow'), 60) is True
    assert round_mem_due(mem, ('site-b', 'fast'), 60) is True


def test_mark_stores_calendar_time_and_key_types_survive():
    """Отметка — текущее календарное время; ключом живёт что угодно хешируемое."""
    mem = {}
    before = time.time()
    for key in (7, 'a', ('a', 1), frozenset({'x'})):
        round_mem_mark(mem, key)
        assert before <= mem[key] <= time.time()

    assert set(mem) == {7, 'a', ('a', 1), frozenset({'x'})}
