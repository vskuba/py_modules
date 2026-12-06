"""`setting__test`: чтение, upsert и удаление настроек — офлайн, база — двойник.

`mysql_get_db_async` подменён курсором-подделкой с логом запросов: проверяем,
как собирается условие области (`None` = `IS NULL`, а не «любой»), порядок
шагов upsert (UPDATE → проверка наличия → INSERT) и пути к `default`. К живой
MySQL тесты не ходят и `.env` для работы не требуют.
"""
import asyncio
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import setting_` спотыкается
# о соседний `setting_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import setting_.setting_ as mod


# ————— двойник базы —————


class _DB:
    """Курсор-подделка: запросы кладутся в `queries`, ответы `fetchone` — из очереди."""

    def __init__(self, replies=(), rowcounts=()):
        self.queries = []          # [(sql, params), ...] по порядку
        self.commits = 0
        self._replies = list(replies)
        self._rowcounts = list(rowcounts)
        self.rowcount = 0
        self.connection = _Conn(self)

    async def execute(self, sql, params=None):
        self.queries.append((sql, params))
        if self._rowcounts:
            self.rowcount = self._rowcounts.pop(0)

    async def fetchone(self):
        return self._replies.pop(0) if self._replies else None


class _Conn:
    def __init__(self, db):
        self._db = db

    async def commit(self):
        self._db.commits += 1


class _Ctx:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *exc):
        return False


def _wire(monkeypatch, replies=(), rowcounts=()):
    db = _DB(replies=replies, rowcounts=rowcounts)
    monkeypatch.setattr(mod, 'mysql_get_db_async', lambda *a, **k: _Ctx(db))
    return db


# ————— условие области —————


def test_scope_condition_general_is_null_pair():
    """Без области — обе колонки `IS NULL`: общая строка и пользовательская — разные."""
    condition, params = mod._scope_condition(None, None)
    assert condition == 'user_id IS NULL AND node_id IS NULL'
    assert params == []


def test_scope_condition_user_scope_binds_only_user():
    """Область пользователя: `user_id = %s`, узел по-прежнему `IS NULL`."""
    condition, params = mod._scope_condition(5, None)
    assert condition == 'user_id = %s AND node_id IS NULL'
    assert params == [5]


def test_scope_condition_node_scope_params_follow_sql():
    """Область узла: порядок параметров обязан идти за порядком `%s` в SQL."""
    condition, params = mod._scope_condition(None, 7)
    assert condition == 'user_id IS NULL AND node_id = %s'
    assert params == [7]


def test_scope_condition_both_params_in_sql_order():
    """Обе области — два плейсхолдера и два параметра в том же порядке."""
    condition, params = mod._scope_condition(5, 7)
    assert condition == 'user_id = %s AND node_id = %s'
    assert params == [5, 7]


def test_scope_condition_zero_is_not_null():
    """`0` — это id, а не «пусто»: ноль привязывается параметром, не `IS NULL`."""
    condition, params = mod._scope_condition(0, 0)
    assert condition == 'user_id = %s AND node_id = %s'
    assert params == [0, 0]


# ————— setting_get —————


def test_get_returns_stored_value_with_general_scope(monkeypatch):
    """Строка есть — ответ «как лежит»; запрос собран по общей области."""
    db = _wire(monkeypatch, replies=[{'value': '42'}])

    async def use():
        return await mod.setting_get('feature.enabled')

    assert asyncio.run(use()) == '42'
    sql, params = db.queries[0]
    assert sql.startswith('SELECT value FROM setting WHERE `key` = %s AND')
    assert 'user_id IS NULL AND node_id IS NULL' in sql
    assert params == ['feature.enabled']


def test_get_default_when_row_missing(monkeypatch):
    """Строки нет — `default`, а не пустая строка и не None в обход договорённости."""
    db = _wire(monkeypatch, replies=[None])

    async def use():
        return await mod.setting_get('missing.key', default='fallback')

    assert asyncio.run(use()) == 'fallback'
    assert len(db.queries) == 1  # один SELECT, ничего не доискиваемся


def test_get_default_is_none_by_default(monkeypatch):
    """`default` не назван — недостающая настройка отвечает None."""
    _wire(monkeypatch, replies=[None])

    async def use():
        return await mod.setting_get('missing.key')

    assert asyncio.run(use()) is None


def test_get_handles_tuple_row(monkeypatch):
    """Курсор отдаёт кортеж, а не словарь — берём первое поле, а не ломаемся."""
    _wire(monkeypatch, replies=[('abc',)])

    async def use():
        return await mod.setting_get('k')

    assert asyncio.run(use()) == 'abc'


def test_get_user_scope_binds_user_after_key(monkeypatch):
    """Область пользователя: параметры идут `[key, user_id]` за плейсхолдерами SQL."""
    db = _wire(monkeypatch, replies=[{'value': 'v'}])

    async def use():
        return await mod.setting_get('k', user_id=3)

    assert asyncio.run(use()) == 'v'
    sql, params = db.queries[0]
    assert 'user_id = %s AND node_id IS NULL' in sql
    assert params == ['k', 3]


def test_get_user_scope_does_not_match_general_row(monkeypatch):
    """`user_id` назван — в условии стоит `user_id = %s`: общую строку так не найти."""
    db = _wire(monkeypatch, replies=[None])

    async def use():
        return await mod.setting_get('k', user_id=3, node_id=9)

    asyncio.run(use())
    sql, params = db.queries[0]
    assert 'user_id = %s' in sql and 'node_id = %s' in sql
    assert params == ['k', 3, 9]


# ————— setting_set —————


def test_set_updates_existing_row_and_commits(monkeypatch):
    """UPDATE задел строку — на этом запись кончена: один запрос и один commit."""
    db = _wire(monkeypatch, rowcounts=[1])

    async def use():
        return await mod.setting_set('k', 'v', dynamic=1)

    assert asyncio.run(use()) is True
    assert len(db.queries) == 1
    sql, params = db.queries[0]
    assert sql.startswith('UPDATE setting SET value = %s, dynamic = %s')
    assert params == ['v', 1, 'k']
    assert db.commits == 1


def test_set_stringifies_non_string_value(monkeypatch):
    """Значение приводится к строке: число 7 уезжает в базу как `'7'`."""
    db = _wire(monkeypatch, rowcounts=[1])

    async def use():
        return await mod.setting_set('k', 7)

    asyncio.run(use())
    _, params = db.queries[0]
    assert params == ['7', 0, 'k']  # dynamic по умолчанию — 0


def test_set_inserts_when_row_absent(monkeypatch):
    """UPDATE не задел ничего и строки нет — три шага: UPDATE, проверка, INSERT."""
    db = _wire(monkeypatch, replies=[None], rowcounts=[0])

    async def use():
        return await mod.setting_set('k', 'v', user_id=3, node_id=9, dynamic=1)

    assert asyncio.run(use()) is True
    assert len(db.queries) == 3
    assert db.queries[1][0].startswith('SELECT id FROM setting')
    sql, params = db.queries[2]
    assert sql.startswith('INSERT INTO setting (`key`, value, user_id, node_id, dynamic)')
    assert params == ('k', 'v', 3, 9, 1)
    assert db.commits == 1


def test_set_no_second_insert_when_row_exists_but_value_unchanged(monkeypatch):
    """rowcount 0 и при неизменившемся значении: проверка нашла строку — INSERT лишён."""
    db = _wire(monkeypatch, replies=[{'id': 5}], rowcounts=[0])

    async def use():
        return await mod.setting_set('k', 'same')

    asyncio.run(use())
    assert len(db.queries) == 2  # UPDATE + SELECT, задвоения строки нет
    assert not any(q[0].startswith('INSERT') for q in db.queries)


def test_set_select_checks_same_scope(monkeypatch):
    """Проверка наличия ищет в той же области, что и UPDATE, — не по всем строкам."""
    db = _wire(monkeypatch, replies=[{'id': 5}], rowcounts=[0])

    async def use():
        return await mod.setting_set('k', 'v', user_id=3)

    asyncio.run(use())
    sql, params = db.queries[1]
    assert 'user_id = %s AND node_id IS NULL' in sql
    assert params == ['k', 3]


# ————— setting_delete —————


def test_delete_builds_scoped_delete_and_commits(monkeypatch):
    """DELETE по общей области: `IS NULL` в обеих колонках, коммит, ответ True."""
    db = _wire(monkeypatch, rowcounts=[1])

    async def use():
        return await mod.setting_delete('k')

    assert asyncio.run(use()) is True
    sql, params = db.queries[0]
    assert sql == ('DELETE FROM setting WHERE `key` = %s '
                   'AND user_id IS NULL AND node_id IS NULL')
    assert params == ['k']
    assert db.commits == 1


def test_delete_true_without_rows_scope_untouched_by_rowcount(monkeypatch):
    """Нечего было удалять — всё равно True: успех меряется не числом строк."""
    db = _wire(monkeypatch, rowcounts=[0])

    async def use():
        return await mod.setting_delete('k', node_id=4)

    assert asyncio.run(use()) is True
    _, params = db.queries[0]
    assert params == ['k', 4]
