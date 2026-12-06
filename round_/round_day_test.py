"""Тесты `round_day`: суточная норма одним диапазоном по местным суткам. Офлайн.

База — подставная запись запросов и очередь `fetchone`: важна форма запроса и
порядок подстановок, а не MySQL. Решения, которые проверяют тесты: имена в
запрос уходят текстом и потому проверяются на входе; дата берётся один раз на
оба плейсхолдера; сутки — диапазон по чистому столбцу (иначе индекс не берётся);
сбой отвечает числом, которое выбрал круг, а не мнением слоя.
"""

# импорт `round_` спотыкается о соседний `round_.py`, когда pytest выставляет каталог
# в `sys.path`; разворачиваем пути так же, как делает `mysql_/mysql__test.py`.
import sys
from pathlib import Path

_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncio

import pytest

import round_.round_day as mod


# ————— вход: имена и отбор —————


def test_empty_where_rejected_before_any_query(monkeypatch):
    """Норма без отбора считала бы всю установку; к базе вообще не идём."""
    db = _wire(monkeypatch)

    with pytest.raises(ValueError, match='нужен `where`'):
        _count('invites', {}, date_column='sent_at', db=db)

    assert db.created == 0


def test_bad_names_rejected_before_any_query(monkeypatch):
    """Имена уезжают в запрос текстом — чужой текст отсекается на входе."""
    db = _wire(monkeypatch)
    good = {'site': 'a'}

    with pytest.raises(ValueError, match='негодное имя'):
        _count('invites; DROP TABLE users', good, date_column='sent_at', db=db)
    with pytest.raises(ValueError, match='негодное имя'):
        _count('invites', good, date_column='sent_at` + 1', db=db)
    with pytest.raises(ValueError, match='негодное имя'):
        _count('invites', {'site` = 1 OR 1': 'a'}, date_column='sent_at', db=db)

    assert db.created == 0                          # ни одного касания базы


def test_digits_and_underscored_names_pass(monkeypatch):
    """Регэксп общий с `sql_build`: буквы, цифры, подчёркивание — годно."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': 1}])

    assert _count('mail_log2', {'site_id': 7}, date_column='dt_sent', db=db) == 1


# ————— форма запроса —————


def test_today_asked_once_and_reused_both_holes(monkeypatch):
    """`NOW()` в двух местах разошёлся бы на границе суток: дата спросилась раз."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': 3}])

    _count('invites', {'site': 'a'}, date_column='sent_at', offset_hours=3, db=db)

    assert len(db.queries) == 2
    today_first = db.queries[0][1]                  # (hours,) у датного запроса
    assert today_first == (3,)
    second = db.queries[1][1]
    assert second.count('2026-12-05') == 2          # то же значение в обеих дырках


def test_local_day_is_range_on_plain_column(monkeypatch):
    """Диапазон по чистому столбцу: выражение над столбцом индекс не берёт."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': 0}])

    _count('invites', {'site': 'a'}, date_column='sent_at', offset_hours=3, db=db)

    query = db.queries[1][0]
    assert '`sent_at` >= TIMESTAMP(%s) - INTERVAL %s HOUR' in query
    assert '`sent_at` < TIMESTAMP(%s) + INTERVAL 1 DAY' in query
    assert 'DATE(`sent_at`)' not in query           # только у DATE(NOW()…)


def test_day_window_shifted_by_offset_in_params(monkeypatch):
    """Местные сутки `[today, today+1)` = серверные со сдвигом на смещение."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': 0}])

    _count('invites', {'site': 'a'}, date_column='sent_at', offset_hours='+3', db=db)

    assert db.queries[1][1] == ('a', '2026-12-05', 3, '2026-12-05', 3)


def test_where_tails_in_dict_order_values_as_params(monkeypatch):
    """Отбор — хвост `AND` по порядку словаря, значения строго подстановкой."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': 0}])

    _count('invites', {'site': 'a', 'kind': 'b' * 40}, date_column='sent_at', db=db)

    query, params = db.queries[1]
    assert 'WHERE `site` = %s AND `kind` = %s' in query
    assert params[:2] == ('a', 'b' * 40)
    assert 'bbbb' not in query                     # значение не в тексте запроса


# ————— ответ —————


def test_count_returns_int_of_number(monkeypatch):
    """Драйвер вернул строку — ответ всё равно число."""
    db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, {'n': '7'}])

    assert _count('invites', {'site': 'a'}, date_column='sent_at', db=db) == 7


def test_missing_answer_counts_zero(monkeypatch):
    """Ни строки, ни поля, ни значения — везде ноль, не `None` и не падение."""
    for row in (None, {}, {'n': None}):
        db = _wire(monkeypatch, rows=[{'d': '2026-12-05'}, row])

        assert _count('invites', {'site': 'a'}, date_column='sent_at', db=db) == 0


def test_no_date_row_still_counts_on_none_today(monkeypatch):
    """Датный запрос пустой — дырки пустые, но это решает база, а не слой; счёт не падал."""
    db = _wire(monkeypatch, rows=[None, {'n': 0}])

    assert _count('invites', {'site': 'a'}, date_column='sent_at', db=db) == 0
    assert db.queries[1][1] == ('a', None, 0, None, 0)


# ————— сбой: решает круг —————


def test_query_failure_returns_unknown_chosen_by_caller(monkeypatch):
    """Упал запрос — ответ `unknown` вызывающего: ноль или потолок, но не мнение слоя."""
    logs = []
    db = _wire(monkeypatch, fail=RuntimeError('база легла'), logs=logs)

    assert _count('invites', {'site': 'a'}, date_column='sent_at', db=db) == 0
    assert _count('invites', {'site': 'a'}, date_column='sent_at',
                  unknown=10 ** 6, what='letters', db=db) == 10 ** 6

    assert logs[-1].startswith('[round] дневной счёт letters не спросился')


def test_connection_failure_is_unknown_too(monkeypatch):
    """Само соединение не открылось — та же пара решений, обход не роняем."""
    _wire(monkeypatch, fail_connect=True)

    assert _count('invites', {'site': 'a'}, date_column='sent_at') == 0
    assert _count('invites', {'site': 'a'}, date_column='sent_at',
                  unknown=10 ** 6) == 10 ** 6


# ————— подставные —————


class _Db:
    """База-подделка: пишет запросы, раздаёт `fetchone` по очереди, умеет падать."""

    def __init__(self, rows=(), fail=None):
        self.rows, self.fail = list(rows), fail
        self.queries = []

    async def execute(self, query, params=None):
        if self.fail:
            raise self.fail
        self.queries.append((query, params))

    async def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _wire(monkeypatch, rows=(), fail=None, fail_connect=False, logs=None):
    """База за фабрикой (как `mysql_get_db_async`), журнал сбоев — в список."""

    class _Factory:
        def __init__(self):
            self.created = 0
            self.db = _Db(rows, fail)

        def __call__(self):
            self.created += 1
            if fail_connect:
                raise ConnectionError('коннект не поднялся')
            return self.db

        @property
        def queries(self):
            return self.db.queries

    factory = _Factory()
    sink = [] if logs is None else logs
    monkeypatch.setattr(mod, 'mysql_get_db_async', factory)
    monkeypatch.setattr(mod, 'logger_info', lambda msg, **kw: sink.append(msg))
    return factory


def _count(table, where, *, db=None, **kw):
    """`db` тесту нужен только чтобы счётчик попаданий был под рукой; запрос — через фабрику."""
    return asyncio.run(mod.round_day_count(table, where, **kw))
