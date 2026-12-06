"""`mysql_schema_test`: разведка схемы своей базы — соединение подменено, разбор по результату.

Стратегия офлайн: `mysql_get_db_async` — единственная дверь в базу; подменяем её
фиктивным менеджером контекста с очередью ответов. Маска в `LIKE`, обертка
«таблицы нет» и форма словаря — вся логика модуля, её и проверяем.
"""
import asyncio
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_schema as mod


# ————— tables —————


def test_tables_mask_becomes_like_pattern():
    db = _Db(many=[[{'table_name': 'orders', 'rows_est': 12, 'comment': 'заказы'}]])

    got = _with(db, mod.mysql_schema_tables, 'order*')

    assert got == [{'table': 'orders', 'rows': 12, 'comment': 'заказы'}]
    # маска shell-звёздочка живёт только в аргументах, в тексте — параметр
    assert db.calls[0][1] == ('order%',)
    assert 'LIKE %s' in db.calls[0][0] and 'DATABASE()' in db.calls[0][0]


def test_tables_nulls_become_zero_and_empty():
    db = _Db(many=[[{'table_name': 't', 'rows_est': None, 'comment': None}]])

    assert _with(db, mod.mysql_schema_tables) == \
        [{'table': 't', 'rows': 0, 'comment': ''}]


def test_tables_empty_answer_is_empty_list():
    db = _Db(many=[None])                       # fetchall вернул None, а не []

    assert _with(db, mod.mysql_schema_tables) == []


# ————— columns —————


def test_columns_shape_and_nullable_flag():
    db = _Db(one=[{'1': 1}],                          # проверка существования
             many=[[{'name': 'id', 'type': 'int', 'nullable': 'NO', 'kv': 'PRI',
                     'comment': None},
                    {'name': 'title', 'type': 'varchar(200)', 'nullable': 'YES',
                     'kv': None, 'comment': 'заголовок'}]])

    got = _with(db, mod.mysql_schema_columns, 'orders')

    assert got == [{'column': 'id', 'type': 'int', 'nullable': False, 'key': 'PRI',
                    'comment': ''},
                   {'column': 'title', 'type': 'varchar(200)', 'nullable': True,
                    'key': '', 'comment': 'заголовок'}]
    assert db.calls[1][1] == ('orders',)


def test_columns_missing_table_raises_before_reading():
    """«Её нет» обязано предшествовать запросу, а не следовать за ошибкой."""
    db = _Db(one=[None])

    with pytest.raises(KeyError, match='таблицы .ghost. в текущей базе нет'):
        _with(db, mod.mysql_schema_columns, 'ghost')

    assert len(db.calls) == 1                    # второй запрос не уходил


# ————— find —————


def test_find_searches_columns_and_tables_by_substring():
    db = _Db(many=[[{'table_name': 'film_tag', 'column_name': 'film_id'}]])

    got = _with(db, mod.mysql_schema_find, 'film')

    assert got == [{'table': 'film_tag', 'column': 'film_id'}]
    assert db.calls[0][1] == ('%film%', '%film%')


def test_find_nothing_returns_empty():
    db = _Db(many=[[]])

    assert _with(db, mod.mysql_schema_find, 'нету') == []


# ————— подставные —————


def _with(db, fn, *args):
    """Корутину функции модуля под подменённым менеджером — как в бою, но без базы.

    Патч обязан жить до конца корутины: возвращённую, но не запущенную, `asyncio.run`
    исполнит уже под настоящим менеджером.
    """

    async def call():
        saved, mod.mysql_get_db_async = mod.mysql_get_db_async, lambda *a, **kw: db
        try:
            return await fn(*args)
        finally:
            mod.mysql_get_db_async = saved

    return asyncio.run(call())


class _Db:
    """Менеджер контекста и курсор в одном лице: очередь ответов на каждый глас."""

    def __init__(self, one=None, many=None):
        self.calls = []
        self._one = list(one or [])
        self._many = list(many or [])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, params=None):
        self.calls.append((sql, params))

    async def fetchone(self):
        return self._one.pop(0) if self._one else None

    async def fetchall(self):
        return self._many.pop(0) if self._many else None
