"""`mysql_watch_test`: счётчик запросов — без базы и без потоков, проверяем сводку.

Стратегия офлайн: модуль ничего сам не делает — он считает и складывает в
память; дверь одна (`mysql_watch_drain`), и та про чистую память. Нормализация
вида запроса, счётчики, «самые долгие значения» и секретные имена — логика
модуля, её и проверяем.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_watch as mod


@pytest.fixture(autouse=True)
def _clean():
    """Счётчик — общая память процесса: каждый тест начинает с чистого."""
    mod.mysql_watch_off()
    yield
    mod.mysql_watch_off()


# ————— вид запроса —————


@pytest.mark.parametrize('query, want', [
    ('SELECT  a\n   FROM t', 'SELECT a FROM t'),
    ('select * from t where id in (%s, %s ,%s)', 'select * from t where id in (%s)'),
    ('WHERE x NOT IN (%s,%s)', 'WHERE x NOT IN (%s)'),
    ('INSERT INTO t (a, b) VALUES (%s), (%s), (%s)', 'INSERT INTO t (a, b) VALUES (%s)'),
    ('SELECT * FROM t WHERE x = %s', 'SELECT * FROM t WHERE x = %s'),   # одиночный — как есть
])
def test_shape_wears_off_the_run(query, want):
    assert mod.mysql_watch_shape(query) == want


def test_shape_capped_by_length(monkeypatch):
    monkeypatch.setattr(mod, 'MYSQL_WATCH_QUERY_MAX', 10)

    assert mod.mysql_watch_shape('SELECT * FROM очень_длинное_имя') == 'SELECT * F'


def test_fingerprint_stable_and_distinguishing():
    a = mod.mysql_watch_fingerprint('SELECT 1')

    assert a == mod.mysql_watch_fingerprint('SELECT 1')
    assert a != mod.mysql_watch_fingerprint('SELECT 2')
    assert len(a) == 32


# ————— счёт —————


def test_disabled_counter_hears_nothing():
    mod.mysql_watch_note('SELECT 1', None, 5, 0)

    assert mod.mysql_watch_drain() == []                       # выключен — тишина


def test_notes_sum_and_drain_takes_once():
    mod.mysql_watch_on('worker')
    mod.mysql_watch_note('SELECT a FROM t', None, 5, 3)
    mod.mysql_watch_note('SELECT a FROM t', None, 15, 1)

    rows = mod.mysql_watch_drain()

    assert len(rows) == 1
    one = rows[0]
    assert one['source'] == 'worker' and one['query'] == 'SELECT a FROM t'
    assert one['hits'] == 2 and one['total_ms'] == 20 and one['max_ms'] == 15
    assert one['total_rows'] == 4 and one['max_rows'] == 3
    assert mod.mysql_watch_drain() == []                       # забирает, а не копирует


def test_off_forgets():
    mod.mysql_watch_on('api')
    mod.mysql_watch_note('SELECT 1', None, 1, 1)
    mod.mysql_watch_off()

    assert mod.mysql_watch_drain() == []


def test_slowest_run_lends_its_values():
    query = 'SELECT * FROM t WHERE a = %s'
    mod.mysql_watch_on('worker')
    mod.mysql_watch_note(query, ('быстро',), 1, 0)
    mod.mysql_watch_note(query, ('медленно',), 90, 0)
    mod.mysql_watch_note(query, ('свежо,но быстро',), 2, 0)

    one = mod.mysql_watch_drain()[0]

    assert 'медленно' in one['slow_args'] and 'свежо' not in one['slow_args']
    assert one['slow_ms'] == 90


def test_secrets_never_reach_the_batch(monkeypatch):
    from mysql_.mysql_log import MYSQL_LOG_MARK

    mod.mysql_watch_on('worker')
    mod.mysql_watch_note("UPDATE t SET password = %s WHERE id = %s",
                         ('hunter2', 7), 5, 1)

    one = mod.mysql_watch_drain()[0]

    assert 'hunter2' not in one['slow_args']                  # журнал читает полпроцесса
    assert MYSQL_LOG_MARK in one['slow_args']


def test_hold_silences_the_drainer():
    mod.mysql_watch_on('worker')

    with mod.mysql_watch_hold():
        mod.mysql_watch_note('SELECT 1', None, 1, 1)          # сброс не считает сам себя

    mod.mysql_watch_note('SELECT 2', None, 1, 1)

    assert [one['query'] for one in mod.mysql_watch_drain()] == ['SELECT 2']


def test_shape_cap_keeps_counting_known(monkeypatch):
    monkeypatch.setattr(mod, 'MYSQL_WATCH_SHAPES_MAX', 2)
    mod.mysql_watch_on('worker')
    for query in ('SELECT 1', 'SELECT 2', 'SELECT 3'):
        mod.mysql_watch_note(query, None, 1, 0)
    mod.mysql_watch_note('SELECT 1', None, 1, 0)              # третий вид — в тишину

    rows = mod.mysql_watch_drain()

    assert {one['query'] for one in rows} == {'SELECT 1', 'SELECT 2'}
    assert next(one for one in rows if one['query'] == 'SELECT 1')['hits'] == 2


def test_note_never_bites_the_caller():
    """Сломанный счётчик не вправе ронять запросы приложения — даже на гнилом входе."""
    class Rotten:
        def __str__(self):
            raise RuntimeError('внутри гнило')

    mod.mysql_watch_on('worker')
    mod.mysql_watch_note(Rotten(), None, 1, 0)                # молча
    assert mod.mysql_watch_drain() == []


# ————— значения —————


def test_args_none_is_empty_text():
    assert mod._args_text('SELECT 1', None) == ''
    assert mod._args_text('SELECT 1', ()) == ''


def test_long_args_cut_with_honest_mark():
    text = mod._args_text('SELECT %s', ('x' * 100_000,))

    assert text.endswith('…[обрезано]')
    assert len(text) == mod.MYSQL_WATCH_ARGS_MAX + len('…[обрезано]')


def test_long_bytes_marked_by_length():
    head = mod._args_cut((b'y' * 50_000,))[0]

    assert head.startswith(b'y' * 10)
    assert 'байт]'.encode() in head and len(head) < 50_000    # помечено, а не молча укорочено
