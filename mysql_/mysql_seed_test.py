"""`mysql_seed_test`: подъём seeded-базы — соединения подменены, решает разбор и решение.

Стратегия офлайн: `mysql_conn_get` — единственная дверь в базу; подменяем её
фабрикой фиктивных соединений с журналом запросов. Выбор последнего файла,
решение «пуста ли база» и подсчёт запросов — логика модуля, её и проверяем.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymysql
import pytest

import mysql_.mysql_seed as mod


@pytest.fixture
def quiet(monkeypatch):
    """Журналирование в этих тестах — шум: проверяем решения, а не прозу в лог."""
    monkeypatch.setattr(mod, 'logger_info', lambda *a, **kw: None)


# ————— разбор seed-файла —————


def test_split_drops_header_and_keeps_semicolon_in_string():
    sql = "-- шапка выгрузки\nINSERT INTO t VALUES ('а;б');\nSELECT 1;\n"

    assert mod.mysql_seed_split(sql) == ["INSERT INTO t VALUES ('а;б')", 'SELECT 1']


# ————— выбор файла —————


def test_latest_picks_name_desc_and_ignores_junk(tmp_path):
    (tmp_path / '2024-01-01.sql').write_text('SELECT 1;', encoding='utf-8')
    (tmp_path / '2025-06-02.sql').write_text('SELECT 2;', encoding='utf-8')
    (tmp_path / 'readme.md').write_text('не sql', encoding='utf-8')

    assert Path(mod._latest(str(tmp_path))).name == '2025-06-02.sql'


def test_latest_without_files_is_empty(tmp_path):
    (tmp_path / 'readme.md').write_text('не sql', encoding='utf-8')

    assert mod._latest(str(tmp_path)) == ''                    # есть, но не seed
    assert mod._latest(str(tmp_path / 'нет-такого')) == ''     # и каталога нет


def test_dir_falls_back_to_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)

    assert mod._dir('') == str(tmp_path / 'data' / 'seeds')
    assert mod._dir('seeds') == str(Path('seeds').resolve())


# ————— пуста ли база —————


def test_fresh_refuses_without_probe():
    """Умолчания нет и быть не может: угаданная таблица дала бы seed по живой базе."""
    with pytest.raises(ValueError, match='probe_table'):
        mod._fresh('   ')


def test_fresh_count_decides(monkeypatch):
    conns = _install(monkeypatch, count=('tuple', 0))
    assert mod._fresh('users') is True

    conns = _install(monkeypatch, count=('tuple', 5))
    assert mod._fresh('users') is False
    assert 'SELECT COUNT(*) FROM `users`' in conns[0].log


def test_fresh_dict_row_too(monkeypatch):
    """Драйвер с dict-курсором отдаёт словарь — счёт в нём тоже находится."""
    _install(monkeypatch, count=('dict', 0))

    assert mod._fresh('users') is True


def test_fresh_error_means_not_fresh(monkeypatch, quiet):
    """Ошибка проверки — «не пуста», а не «пуста»: seed на живую базу задвоил бы справочники."""
    def boom(sql):
        raise pymysql.err.OperationalError(1146, 'нет таблицы')

    _install(monkeypatch, execute_boom=boom)

    assert mod._fresh('опечатка') is False


def test_fresh_closes_connection(monkeypatch):
    conns = _install(monkeypatch, count=('tuple', 0))
    mod._fresh('users')

    assert conns[0].closed                       # соединение из пула должно возвращаться


# ————— mysql_seed_up —————


def test_up_applies_latest_when_db_is_empty(tmp_path, monkeypatch, quiet):
    (tmp_path / '02.sql').write_text('INSERT INTO a VALUES (1);\nINSERT INTO b VALUES (2);',
                                     encoding='utf-8')
    conns = _install(monkeypatch, count=('tuple', 0))

    got = mod.mysql_seed_up('users', str(tmp_path))

    assert got['applied'] and got['statements'] == 2 and got['reason'] == ''
    assert got['file'] == str(tmp_path / '02.sql')
    applied = [one for conn in conns for one in conn.log]
    assert 'SELECT COUNT(*) FROM `users`' in applied
    assert 'INSERT INTO a VALUES (1)' in applied and 'INSERT INTO b VALUES (2)' in applied
    assert conns[-1].committed and not conns[-1].rolled


def test_up_skips_populated_database(tmp_path, monkeypatch, quiet):
    (tmp_path / '02.sql').write_text('INSERT INTO a VALUES (1);', encoding='utf-8')
    conns = _install(monkeypatch, count=('dict', 40))

    got = mod.mysql_seed_up('users', str(tmp_path))

    assert got == {'applied': False, 'file': str(tmp_path / '02.sql'),
                   'statements': 0, 'reason': 'база не пуста'}
    assert not any('INSERT' in one for conn in conns for one in conn.log)


def test_up_without_files_says_so(tmp_path, monkeypatch, quiet):
    _install(monkeypatch, count=('tuple', 0))

    got = mod.mysql_seed_up('users', str(tmp_path / 'пусто'))

    assert got['applied'] is False and got['reason'] == 'нет файлов'


def test_up_failure_rolls_back_whole(tmp_path, monkeypatch, quiet):
    """Полуприменённый seed хуже неприменённого: повтор уже не пройдёт проверку пустоты."""
    (tmp_path / '02.sql').write_text('INSERT INTO a VALUES (1);\nINSERT INTO b VALUES (2);',
                                     encoding='utf-8')

    def boom(sql):
        if 'INSERT INTO b' in sql:
            raise pymysql.err.IntegrityError(1062, 'дубликат')

    conns = _install(monkeypatch, count=('tuple', 0), execute_boom=boom)

    with pytest.raises(pymysql.err.IntegrityError):
        mod.mysql_seed_up('users', str(tmp_path))

    assert conns[-1].rolled and not conns[-1].committed and conns[-1].closed


# ————— подставные —————


def _install(monkeypatch, count=None, execute_boom=None):
    """Фабрика фиктивных соединений: журнал запросов, флажки commit/rollback/close.

    Каждое обращение к базе получает свежее соединение — как в бою: `_fresh` и
    применение держат соединения раздельно.
    """
    conns = []

    def get():
        conns.append(_Conn(conns, count, execute_boom))
        return conns[-1]

    monkeypatch.setattr(mod, 'mysql_conn_get', get)
    return conns


class _Conn:
    def __init__(self, conns, count, execute_boom):
        self.log = []
        self.committed = self.rolled = self.closed = False
        self.count = count
        self.execute_boom = execute_boom

    def cursor(self):
        return _Cur(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled = True

    def close(self):
        self.closed = True


class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        self.conn.log.append(sql)
        if self.conn.execute_boom:
            self.conn.execute_boom(sql)

    def fetchone(self):
        kind, value = self.conn.count if self.conn.count else ('tuple', None)
        return {'COUNT(*)': value} if kind == 'dict' else (value,)
