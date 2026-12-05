"""`mysql_query_test`: разовый запрос к базе — соединение подставлено, всё остальное своё.

Стратегия офлайн: `pymysql.connect` и маршрут — подменные; а разбор «читающий
ли запрос», сборка адресов из `.env`-ключей, форматирование выдачи и ожидание
перемены — чистая логика модуля, её и проверяем по результату.
"""
import contextlib
import csv as _csv_mod
import json
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymysql
import pytest

import mysql_.mysql_query as mod


# ————— читающий запрос —————


@pytest.mark.parametrize('sql,expected', [
    ('SELECT 1', True),
    ('  select now()', True),
    ('SHOW TABLES', True),
    ('WITH x AS (SELECT 1) SELECT * FROM x', True),
    # Точка с запятой внутри строки — не разделитель: иначе честный читальщик
    # получает отказ «меняет данные».
    ("SELECT * FROM t WHERE output LIKE '%;%'", True),
    ('-- комментарий\nSELECT 1', True),
    ('SELECT 1; SELECT 2', True),
    ('SELECT 1; UPDATE t SET a = 1', False),
    ('UPDATE t SET a = 1', False),
    ('', False),
    ('# только комментарий', False),
])
def test_read_only(sql, expected):
    assert mod.mysql_query_read_only(sql) is expected


# ————— адрес: своя база и профиль —————


def test_target_own_base_from_env(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_host_address', lambda root='': ('db-box', 3307))
    _env(monkeypatch, {'MYSQL_DATABASE': 'project'})

    assert mod.mysql_query_target() == {'host': 'db-box', 'port': 3307,
                                        'user': 'developer', 'password': '',
                                        'database': 'project', 'ssl': False, 'wireguard': ''}


def test_target_profile_reads_prefixed_keys(monkeypatch):
    roots = []
    _env(monkeypatch, {'MYSQL_STAGING_HOST': 'remote.db', 'MYSQL_STAGING_PORT': '3307',
                       'MYSQL_STAGING_USER': 'su', 'MYSQL_STAGING_SSL': 'require',
                       'MYSQL_STAGING_WIREGUARD': 'stage.conf'}, roots=roots)

    got = mod.mysql_query_target(profile='staging')

    assert got['host'] == 'remote.db' and got['port'] == 3307 and got['ssl'] is True
    assert got['wireguard'] == 'stage.conf'
    assert set(roots) == {'.'}  # ключи профиля — из текущего каталога, не у соседа


def test_target_profile_without_host_raises(monkeypatch):
    _env(monkeypatch, {})
    with pytest.raises(RuntimeError, match='профиль stage не заведён.*MYSQL_STAGE_HOST'):
        mod.mysql_query_target(profile='stage')


# ————— маршрут —————


def test_route_direct_when_answers(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: True)

    with mod.mysql_query_route(_target()) as (host, port):
        assert (host, port) == ('db', 3306)


def test_route_silent_about_vpn_when_silent_address(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: False)

    with pytest.raises(RuntimeError, match='не отвечает — VPN включён?'):
        with mod.mysql_query_route(_target()):
            pass


def test_route_raises_own_tunnel_when_wireguard_down(monkeypatch):
    seen = []
    monkeypatch.setattr(mod, 'net_wireguard_up', lambda: False)

    @contextlib.contextmanager
    def tcp(cfg, host, port):
        seen.append((cfg, host, port))
        yield '127.0.0.1', 55555

    monkeypatch.setattr(mod, 'net_wireguard_tcp', tcp)

    with mod.mysql_query_route(_target(wireguard='stage.conf')) as route:
        assert route == ('127.0.0.1', 55555)
    assert seen == [('stage.conf', 'db', 3306)]


def test_route_skips_tunnel_when_system_wireguard_up(monkeypatch):
    # Тот же ключ дважды рвал бы обоих — при поднятом wg0 идём напрямую.
    monkeypatch.setattr(mod, 'net_wireguard_up', lambda: True)

    def no_tunnel(*a, **kw):
        raise AssertionError('туннель не нужен')

    monkeypatch.setattr(mod, 'net_wireguard_tcp', no_tunnel)
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: True)

    with mod.mysql_query_route(_target(wireguard='stage.conf')) as route:
        assert route == ('db', 3306)


# ————— выполнение —————


def test_run_returns_columns_rows_and_closes(monkeypatch):
    connection = _connection(rows=[{'id': 1, 'name': 'привет'.encode()}], description=[('id',), ('name',)])
    seen = _run_sensors(monkeypatch, connection)

    got = mod.mysql_query_run('SELECT * FROM t', (5,))

    assert got == {'columns': ['id', 'name'], 'rows': [{'id': 1, 'name': 'привет'}],
                   'affected': 2}
    assert seen['connect']['autocommit'] is True
    assert seen['connect']['database'] == 'project'
    assert seen['connect']['ssl'] is None
    assert seen['connect']['connect_timeout'] == 10
    assert connection.closed == ['closed']


def test_run_overrides_and_ssl(monkeypatch):
    seen = _run_sensors(monkeypatch, _connection(), ssl=True)
    mod.mysql_query_run('SELECT 1', database='other')

    assert seen['connect']['database'] == 'other'
    assert seen['connect']['ssl'] == {'check_hostname': False}  # TLS без проверки сертификата


def test_run_sends_none_for_empty_params(monkeypatch):
    connection = _connection()
    _run_sensors(monkeypatch, connection)
    mod.mysql_query_run('SELECT 1')

    assert connection.executed == [('SELECT 1', None)]


def test_run_limit_cuts_rows(monkeypatch):
    _run_sensors(monkeypatch, _connection(rows=[{'id': 1}, {'id': 2}, {'id': 3}],
                                          description=[('id',)]))
    assert len(mod.mysql_query_run('SELECT 1', limit=2)['rows']) == 2


def test_run_write_query_has_no_rows(monkeypatch):
    connection = _connection(description=None, affected=7)
    _run_sensors(monkeypatch, connection)

    got = mod.mysql_query_run('UPDATE t SET a = 1')

    assert got == {'columns': [], 'rows': [], 'affected': 7}


def test_run_connection_refused_says_not_let_in(monkeypatch):
    def refuse(**kw):
        raise pymysql.err.OperationalError(1045, 'Access denied')

    _run_sensors(monkeypatch, _connection(), connect=refuse)

    with pytest.raises(RuntimeError, match=r'База db:3306 не пустила: .*Access denied'):
        mod.mysql_query_run('SELECT 1')


def test_run_rejected_query_closes_connection(monkeypatch):
    connection = _connection(fail='1064 syntax error')
    _run_sensors(monkeypatch, connection)

    with pytest.raises(RuntimeError, match='Запрос отвергнут'):
        mod.mysql_query_run('SELCT 1')
    assert connection.closed == ['closed']


# ————— ожидание перемены —————


def test_await_refuses_write_query():
    with pytest.raises(RuntimeError, match='await ставится только на читающий'):
        mod.mysql_query_await('UPDATE t SET a = 1')


def test_await_returns_when_value_moves(monkeypatch):
    _clock(monkeypatch)
    answers = [{'columns': ['m'], 'rows': [{'m': 1}]}, {'columns': ['m'], 'rows': [{'m': 2}]}]
    monkeypatch.setattr(mod, 'mysql_query_run', lambda *a, **kw: answers.pop(0))

    got = mod.mysql_query_await('SELECT MAX(id) AS m FROM t', after='1')

    assert got['ok'] is True and got['value'] == '2' and got['rounds'] == 2


def test_await_sets_baseline_from_first_poll(monkeypatch):
    _clock(monkeypatch)
    answers = [{'columns': ['m'], 'rows': [{'m': 10}]}, {'columns': ['m'], 'rows': [{'m': 11}]}]
    monkeypatch.setattr(mod, 'mysql_query_run', lambda *a, **kw: answers.pop(0))

    assert mod.mysql_query_await('SELECT MAX(id) AS m FROM t')['baseline'] == '10'


def test_await_timeout_is_error_value_not_exception(monkeypatch):
    clock = _clock(monkeypatch)
    monkeypatch.setattr(mod, 'mysql_query_run',
                        lambda *a, **kw: {'columns': ['m'], 'rows': [{'m': 5}]})

    got = mod.mysql_query_await('SELECT MAX(id) AS m FROM t', after='5', timeout=5, interval=1)

    assert got['ok'] is False
    assert got['error'] == 'без перемены за 5 с'
    assert got['rounds'] == 6 and clock.now == 5  # sleeps не сжигают контекст зря


# ————— показ результата —————


def test_format_table_pads_and_counts():
    result = {'columns': ['id', 'name'],
              'rows': [{'id': 1, 'name': 'раз\nдва'}, {'id': 22, 'name': None}]}
    out = mod.mysql_query_format(result)
    lines = out.splitlines()

    assert lines[1] == '--  -------'
    assert lines[2] == '1   раз два'  # перевод строки не ломит сетку
    assert lines[3].rstrip() == '22'  # None — пустая клетка
    assert lines[4] == '(строк: 2)'


def test_format_without_columns_reports_affected():
    assert mod.mysql_query_format({'columns': [], 'rows': [], 'affected': 7}) == 'строк изменено: 7'


def test_format_json_roundtrip_cyrillic():
    result = {'columns': ['name'], 'rows': [{'name': 'привет'}]}

    assert json.loads(mod.mysql_query_format(result, style='json')) == [{'name': 'привет'}]


def test_format_csv_quotes_only_when_needed():
    result = {'columns': ['a', 'b'], 'rows': [{'a': 'прост', 'b': 'сказал "привет, мир"'}]}
    out = mod.mysql_query_format(result, style='csv')

    assert out.splitlines()[0] == 'a,b'
    assert _csv_mod.reader([out.splitlines()[1]]).__next__() == ['прост', 'сказал "привет, мир"']


def test_cell_caps_at_column_width():
    assert len(mod._cell('х' * 200)) == mod.MYSQL_QUERY_CELL_WIDTH
    assert mod._cell('х' * mod.MYSQL_QUERY_CELL_WIDTH) == 'х' * mod.MYSQL_QUERY_CELL_WIDTH


def test_row_json_safe_stringifies_exotic():
    row = {'d': datetime(2026, 2, 5, 9, 30), 'n': Decimal('1.50'),
           'b': 'да'.encode(), 'i': None}

    assert mod._row_json_safe(row) == {'d': '2026-02-05 09:30:00', 'n': '1.50',
                                       'b': 'да', 'i': None}


# ————— запуск как программы —————


def test_cli_help_exits_zero():
    root = str(Path(__file__).resolve().parents[1])
    got = subprocess.run([sys.executable, '-m', 'mysql_.mysql_query', '--help'],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0 and 'usage' in got.stdout.lower()


# ————— помощники —————


def _target(**over):
    return {'host': 'db', 'port': 3306, 'user': 'u', 'password': 'p',
            'database': 'project', 'ssl': False, 'wireguard': '', **over}


def _env(monkeypatch, values, roots=None):
    def setting(key, default='', root=''):
        if roots is not None:
            roots.append(root)
        return values.get(key, default)

    monkeypatch.setattr(mod, 'config_setting', setting)


def _connection(rows=(), description=(), affected=2, fail=''):
    return _Conn(rows, list(description or ()), affected, fail)


def _run_sensors(monkeypatch, connection, connect=None, ssl=False):
    """Заглушки подключения и маршрута; возвращает журнал аргументов `connect`."""
    seen = {}
    _target_patch = _target(ssl=ssl)

    def fake_connect(**kw):
        seen.update(connect=kw)
        if connect:
            return connect(**kw)
        return connection

    monkeypatch.setattr(mod, 'pymysql', SimpleNamespace(
        connect=fake_connect, Error=pymysql.Error,
        cursors=SimpleNamespace(DictCursor='dict')))
    monkeypatch.setattr(mod, 'mysql_query_target', lambda *a, **kw: _target_patch)

    @contextlib.contextmanager
    def fake_route(target):
        yield 'db', 3306

    monkeypatch.setattr(mod, 'mysql_query_route', fake_route)

    return seen


class _Conn:
    def __init__(self, rows, description, affected, fail=''):
        self._state = (list(rows), description or None, affected, fail)
        self.closed = []
        self.executed = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self._state[3]:
            raise pymysql.err.ProgrammingError(self._state[3])
        return self._state[2]

    def fetchall(self):
        return self._state[0]

    @property
    def description(self):
        return self._state[1]

    def close(self):
        self.closed.append('closed')


def _clock(monkeypatch):
    """Время по требованию: await-тесты считаются на псевдо-секундах, не по стенке."""
    clock = _FakeTime()
    monkeypatch.setattr(mod, 'time', clock)
    return clock


class _FakeTime:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
