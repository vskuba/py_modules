"""`backup_engine_test`: дамп и восстановление — утилиты подставлены, файл настоящий.

Стратегия офлайн: `mysqldump`/`mysql` — это `subprocess.run`, его подменяем и
смотрим, что ушла правильная команда; сам файл дампа (gzip) пишем и читаем по-
настоящему в `tmp_path`. Главное, что проверяем: пароль едет в `MYSQL_PWD`, а
не в аргументы (аргументы видно в `ps`), и что путь с драйвером достает дамп
без утилит.
"""
import gzip
import sys
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.backup_engine as mod

_ARGS = dict(host='db.local', port=3307, user='developer', password='супер-секрет',
             db='project')


# ————— дамп штатной утилитой —————


def test_dump_writes_gz_and_hides_password(tmp_path, monkeypatch):
    seen = _stub_run(monkeypatch, stdout=b'-- MySQL dump 10.13\n')
    path = str(tmp_path / 'dump.gz')

    mod.backup_engine_dump(path, **_ARGS)

    with gzip.open(path, 'rb') as archive:
        assert archive.read() == b'-- MySQL dump 10.13\n'
    assert seen['env']['MYSQL_PWD'] == 'супер-секрет'
    assert 'супер-секрет' not in ' '.join(seen['command'])  # в `ps` пароля быть не может
    assert '--single-transaction' in seen['command']  # снимок без локов, панель живёт
    assert seen['command'][0] == 'mysqldump'
    assert seen['command'][-1] == 'project'


def test_dump_failure_raises_stderr_and_writes_nothing(tmp_path, monkeypatch):
    _stub_run(monkeypatch, returncode=2, stderr=b'Access denied for user')
    path = str(tmp_path / 'dump.gz')

    with pytest.raises(RuntimeError, match='Access denied'):
        mod.backup_engine_dump(path, **_ARGS)
    assert not Path(path).exists()


# ————— дамп драйвером, когда утилиты нет в образе —————


def test_dump_falls_back_to_pymysql(tmp_path, monkeypatch):
    def no_utility(*a, **kw):
        raise FileNotFoundError('mysqldump')

    monkeypatch.setattr(mod.subprocess, 'run', no_utility)
    monkeypatch.setattr(mod, 'logger_info', lambda *a, **kw: None)

    closed = []
    cursor = _FakeCursor([('Tables_in_project', 'users'), ('Tables_in_project', 'logs')])
    connection = _FakeConnection(cursor, closed)
    seen = {}

    def connect(**kw):
        seen.update(kw)
        return connection

    monkeypatch.setattr(mod, 'pymysql', SimpleNamespace(
        connect=connect, cursors=SimpleNamespace(DictCursor=object)))
    monkeypatch.setattr(mod, 'sql_export_tables',
                        lambda conn, tables, db='': 'EXPORT:' + ','.join(tables))
    path = str(tmp_path / 'dump.gz')

    mod.backup_engine_dump(path, **_ARGS)

    with gzip.open(path, 'rb') as archive:
        assert archive.read() == b'EXPORT:users,logs'
    assert (seen['host'], seen['port'], seen['db']) == ('db.local', 3307, 'project')
    assert closed == ['closed']  # соединение закрыто даже на удачном пути


def test_pymysql_path_closes_connection_on_failure(tmp_path, monkeypatch):
    closed = []
    connection = _FakeConnection(_FakeCursor([]), closed)
    monkeypatch.setattr(mod, 'pymysql', SimpleNamespace(
        connect=lambda **kw: connection, cursors=SimpleNamespace(DictCursor=object)))

    def boom(*a, **kw):
        raise RuntimeError('сбой')

    monkeypatch.setattr(mod, 'sql_export_tables', boom)

    with pytest.raises(RuntimeError, match='сбой'):
        mod._backup_engine_dump_pymysql(str(tmp_path / 'd.gz'), **_ARGS)
    assert closed == ['closed']


# ————— восстановление —————


def test_restore_feeds_client_and_hides_password(tmp_path, monkeypatch):
    path = str(tmp_path / 'dump.gz')
    with gzip.open(path, 'wb') as archive:
        archive.write(b'INSERT 1;\nINSERT 2;\n')

    seen = _stub_run(monkeypatch)
    mod.backup_engine_restore(path, **_ARGS)

    assert seen['input'] == b'INSERT 1;\nINSERT 2;\n'
    assert seen['env']['MYSQL_PWD'] == 'супер-секрет'
    assert 'супер-секрет' not in ' '.join(seen['command'])
    assert seen['command'][0] == 'mysql' and seen['command'][-1] == 'project'


def test_restore_without_client_says_it_plainly(tmp_path, monkeypatch):
    def no_utility(*a, **kw):
        raise FileNotFoundError('mysql')

    monkeypatch.setattr(mod.subprocess, 'run', no_utility)
    path = str(tmp_path / 'dump.gz')
    with gzip.open(path, 'wb') as archive:
        archive.write(b'X')

    with pytest.raises(RuntimeError, match='клиента mysql нет в образе'):
        mod.backup_engine_restore(path, **_ARGS)


def test_restore_error_carries_stderr(tmp_path, monkeypatch):
    _stub_run(monkeypatch, returncode=1, stderr=b'ERROR 1062: Duplicate entry')
    path = str(tmp_path / 'dump.gz')
    with gzip.open(path, 'wb') as archive:
        archive.write(b'X')

    with pytest.raises(RuntimeError, match='Duplicate entry'):
        mod.backup_engine_restore(path, **_ARGS)


# ————— помощники —————


def _stub_run(monkeypatch, returncode=0, stdout=b'', stderr=b''):
    """Подстановка `subprocess.run`: помнит команду/среду/вход и отвечает как попало."""
    seen = {}

    def run(command, **kw):
        seen.update(command=command, env=kw.get('env'), input=kw.get('input'))
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(mod.subprocess, 'run', run)

    return seen


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        assert sql == 'SHOW TABLES'

    def fetchall(self):
        return [dict([row]) for row in self._rows]  # DictCursor отдаёт словари


class _FakeConnection:
    def __init__(self, cursor, closed, export_fails=False):
        self._cursor, self._closed = cursor, closed
        self._export_fails = export_fails

    def cursor(self):
        return self._cursor

    def close(self):
        self._closed.append('closed')
