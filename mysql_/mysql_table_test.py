"""`mysql_table_test`: метаданные полей из комментариев — соединение подменено.

Стратегия офлайн: `mysql_get_db_async` — единственная дверь; подменяем её
фиктивным менеджером. Разбор комментария `ключ: значение|…` и правило «любая
неудача — пустой словарь» — вся логика модуля, её и проверяем.
"""
import asyncio
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mysql_.mysql_table as mod


def test_metadata_parses_keyed_comment():
    db = _Db(rows=[{'Field': 'title', 'Comment': 'label: Заголовок|type:str'},
                   {'Field': 'url', 'Comment': 'hint: http://хост:80/путь'}])

    got = _with(db, mod.mysql_table_metadata_get, 'users')

    assert got['title'] == {'comment': 'label: Заголовок|type:str',
                            'comment_metadata': {'label': 'Заголовок', 'type': 'str'}}
    # двоичие в значении — не разделитель: режем один раз, ключ отделён первым
    assert got['url']['comment_metadata'] == {'hint': 'http://хост:80/путь'}
    assert db.calls == ['SHOW FULL COLUMNS FROM `users`']


def test_metadata_empty_and_prose_comments_are_empty_dicts():
    db = _Db(rows=[{'Field': 'a', 'Comment': None},
                   {'Field': 'b', 'Comment': 'Просто описание по-русски'}])

    got = _with(db, mod.mysql_table_metadata_get, 't')

    assert got['a'] == {'comment': '', 'comment_metadata': {}}
    assert got['b'] == {'comment': 'Просто описание по-русски',
                        'comment_metadata': {}}          # prose — не метаданные


def test_metadata_failure_is_empty_not_exception():
    """Метаданные — украшение: сломанная таблица не должна ронять то, что их просит."""
    db = _Db(boom=RuntimeError('таблицы нет'))

    assert _with(db, mod.mysql_table_metadata_get, 'призрак') == {}


# ————— подставные —————


def _with(db, fn, *args):
    """Патч обязан жить до конца корутины: потому `await` внутри, а не вокруг."""

    async def call():
        saved, mod.mysql_get_db_async = mod.mysql_get_db_async, lambda *a, **kw: db
        try:
            return await fn(*args)
        finally:
            mod.mysql_get_db_async = saved

    return asyncio.run(call())


class _Db:
    def __init__(self, rows=None, boom=None):
        self.calls = []
        self._rows = rows or []
        self.boom = boom

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql):
        self.calls.append(sql)
        if self.boom:
            raise self.boom

    async def fetchall(self):
        return self._rows
