"""`mysql_migration_up`: накат на старте приложения — mysql и yoyo подставлены.

Ни базы, ни yoyo: `pymysql.connect`, `get_backend`, `read_migrations` подменены.
Проверяем решения модуля: разбор адреса, умолчания соединения, путь миграций от файла,
переживание отказа `CREATE DATABASE` и то, что накат идёт под блокировкой.
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

import mysql_.migration.mysql_migration_up as mod


class _Conn:
    def __init__(self, log, fail_sql=False):
        self.log, self.fail_sql = log, fail_sql

    def cursor(self):
        return _Cursor(self.log, self.fail_sql)

    def close(self):
        self.log.append(('close',))


class _Cursor:
    def __init__(self, log, fail_sql=False):
        self.log, self.fail_sql = log, fail_sql

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query):
        self.log.append(('sql', query))
        if self.fail_sql:
            raise RuntimeError('access denied')


class _Backend:
    def __init__(self, log, to_apply):
        self.log, self._to_apply = log, to_apply
        self.events = []

    def to_apply(self, migrations):
        self.log.append(('to_apply', migrations))
        return self._to_apply

    def lock(self):
        return _Lock()

    def apply_migrations(self, migrations):
        # фиксируем, был ли lock взят в момент наката
        self.log.append(('apply', migrations, bool(LOCKED)))


class _Lock:
    def __enter__(self):
        LOCKED.append(True)
        return self

    def __exit__(self, *exc):
        LOCKED.pop()
        return False


LOCKED = []


def _run(monkeypatch, log, url='mysql://u:p@h:3307/appdb',
         migrations='some', to_apply='same', create_fails=False):
    """Вызов модуля с подставленными mysql/yoyo: лог вызовов и строк журнала."""
    LOCKED.clear()
    migs = [SimpleNamespace(path='/proj/migrations/20240101_x.sql')] \
        if migrations == 'some' else []
    backend = _Backend(log, migs if to_apply == 'same' else [])
    monkeypatch.setattr(mod, 'mysql_get_url', lambda: url)
    monkeypatch.setattr(mod, 'pymysql', type('P', (), {
        'connect': staticmethod(lambda **kw: (log.append(('connect', kw)),
                                             _Conn(log, create_fails))[1])}))
    monkeypatch.setattr(mod, 'get_backend',
                        lambda u: (log.append(('backend', u)), backend)[1])
    monkeypatch.setattr(mod, 'read_migrations',
                        lambda p: (log.append(('read_migrations', p)), migs)[1])
    logs = []
    monkeypatch.setattr(mod, 'logger_info', lambda msg, **kw: logs.append(msg))
    mod.mysql_migration_up()
    return logs


def test_database_created_before_yoyo_from_url(monkeypatch):
    """Адрес разбирается: имя базы — из пути URL, соединение — по хосту и порту."""
    log = []
    _run(monkeypatch, log)
    connect = next(t[1] for t in log if t[0] == 'connect')
    assert connect == {'host': 'h', 'user': 'u', 'password': 'p', 'port': 3307}
    sql = next(t[1] for t in log if t[0] == 'sql')
    assert 'CREATE DATABASE IF NOT EXISTS `appdb`' in sql
    # тот же адрес уходит бэкенду yoyo, порядок: сначала база, потом backend
    assert [k for k, *_ in log] == ['connect', 'sql', 'close', 'backend',
                                    'read_migrations', 'to_apply', 'apply']


def test_connect_defaults_when_url_bare(monkeypatch):
    """Голый URL — умолчания mysql/developer/password/3306, а не падение."""
    log = []
    _run(monkeypatch, log, url='mysql:///appdb')
    connect = next(t[1] for t in log if t[0] == 'connect')
    assert connect == {'host': 'mysql', 'user': 'developer',
                       'password': 'password', 'port': 3306}


def test_database_create_failure_is_survived(monkeypatch):
    """Отказ CREATE DATABASE — строка в журнал, yoyo идёт своим путём дальше."""
    log = []
    logs = _run(monkeypatch, log, create_fails=True)
    assert any('ошибка при создании базы' in m for m in logs)
    assert 'apply' in [k for k, *_ in log]        # yoyo дошёл до наката, несмотря на отказ
    assert 'Все миграции успешно применены' in logs


def test_no_migration_files_says_so(monkeypatch):
    """Каталог пуст — «Миграции не найдены», бэкенд не спрашивают о накате."""
    log = []
    logs = _run(monkeypatch, log, migrations='none')
    assert 'Миграции не найдены' in logs
    assert not [k for k, *_ in log if k in ('to_apply', 'apply')]
    assert LOCKED == []


def test_all_already_applied_skips_lock(monkeypatch):
    """Новых нет — блокировку не берём: чужой накат не ждёт и не мешает."""
    log = []
    logs = _run(monkeypatch, log, to_apply='none')
    assert 'Новых миграций для применения нет' in logs
    assert not [k for k, *_ in log if k == 'apply']
    assert LOCKED == []


def test_apply_runs_under_lock(monkeypatch):
    """Накат — под lock() backend'а, ровно тем списком, что вернул to_apply."""
    log = []
    logs = _run(monkeypatch, log)
    to_apply = next(t[1] for t in log if t[0] == 'to_apply')
    applied, locked = next((t[1], t[2]) for t in log if t[0] == 'apply')
    assert applied == to_apply and applied
    assert locked and LOCKED == []        # накат был под lock, к возврату лок отпущен
    assert 'Будет применено миграций: 1' in logs
    assert any('Применение: 20240101_x.sql' in m for m in logs)


def test_migrations_path_is_from_file_not_cwd(monkeypatch, tmp_path):
    """Путь к миграциям отсчитан от файла: смена cwd его не двигает."""
    log = []
    monkeypatch.chdir(tmp_path)
    _run(monkeypatch, log)
    got = next(t[1] for t in log if t[0] == 'read_migrations')
    expected = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(mod.__file__)),
                                            '..', '..', '..', 'migrations'))
    assert got == expected
    # и это ровно каталог `migrations` через три уровня вверх от файла модуля
    assert Path(got) == Path(mod.__file__).resolve().parents[3] / 'migrations'
