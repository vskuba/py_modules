"""`mysql_remote_test`: разовый запрос к проду — ssh подменён, проверяем собранный скрипт и разбор.

Стратегия офлайн: `ssh_x` — единственная дверь наружу; подменяем её записью
вызовов и готовыми ответами. Решение «читать или править», разбор имени в
запрос, путь до `.env` и разбор TSV — чистая логика этого модуля, её и
проверяем по результату.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_remote as mod


# ————— читать или править —————


@pytest.mark.parametrize('sql', [
    'SELECT 1', 'show tables', 'DESCRIBE t', 'desc t', 'explain select 1',
    'WITH x AS (SELECT 1) SELECT * FROM x',
    "SELECT 'а;б'",                       # `;` внутри строки — один читающий запрос
    '-- разведка\nSELECT 1',               # шапка-комментарий не команда
    'SELECT 1; SELECT 2',
])
def test_read_only_words_pass(sql):
    assert mod._mysql_remote_read_only(sql) is True


@pytest.mark.parametrize('sql', [
    '',                                     # пусто — не читающий: отказ, а не «пусто ок»
    'UPDATE t SET a = 1',
    'SELECT 1; DELETE FROM t',              # читающий запрос, а внутри правка
    'INSERT INTO t VALUES (1)',
    'LOAD DATA INFILE "x" INTO TABLE t',
])
def test_write_words_refused(sql):
    assert mod._mysql_remote_read_only(sql) is False


def test_write_guard_refuses_without_ssh(monkeypatch):
    """Без `write=True` до хоста не доходит ни слова: сам вызов — провал теста."""
    def boom(*a, **kw):
        raise AssertionError('правки без write=True до хоста доходить не должны')

    monkeypatch.setattr(mod, 'ssh_x', boom)
    got = mod.mysql_remote_sql('DELETE FROM t', 'prod')

    assert got['code'] == -2 and 'write=True' in got['error'] and got['output'] == ''


def test_write_true_passes_through(monkeypatch):
    monkeypatch.setattr(mod, 'ssh_x', lambda *a, **kw: {'code': 0, 'output': 'ok', 'error': ''})

    assert mod.mysql_remote_sql('DELETE FROM t', 'prod', write=True)['output'] == 'ok'


# ————— сборка скрипта —————


def test_script_loads_env_on_host_and_keeps_secret_out(monkeypatch):
    """Учётки читаются там: `set -a`, `. файл`, пароль только через окружение контейнера."""
    seen = _capture_ssh(monkeypatch)

    mod.mysql_remote_sql('SELECT 1', 'prod', container='prod-mysql',
                         env_file='.env.prod', app_dir='~/app')
    script = '\n'.join(seen['script'])

    assert script.startswith('cd "$HOME/app"')          # тильда разбирается вне кавычек
    assert 'set -a\n. ./.env.prod\nset +a' in script
    assert 'docker exec -i -e MYSQL_PWD="$MYSQL_PASSWORD" prod-mysql mysql' in script
    assert '--default-character-set=utf8mb4' in script  # без неё кириллица в JSON бьётся
    assert script.endswith(' -u"$MYSQL_USER" "$MYSQL_DATABASE"')
    assert seen['args'] == {'DSH_SQL': 'SELECT 1'}      # SQL не светится в argv
    assert seen['quiet'] == mod.MYSQL_REMOTE_QUIET


def test_rows_flag_switches_table_to_bare_tabs(monkeypatch):
    """`rows=True` — голые строки (`-N -B`) для разбора; без него человек видит таблицу."""
    seen = _capture_ssh(monkeypatch)
    mod.mysql_remote_sql('SELECT 1', 'prod', rows=True)
    assert '-N -B' in '\n'.join(seen['script']) and ' -t ' not in '\n'.join(seen['script'])

    seen = _capture_ssh(monkeypatch)
    mod.mysql_remote_sql('SELECT 1', 'prod')
    assert '-t ' in '\n'.join(seen['script']) and '-N -B' not in '\n'.join(seen['script'])


def test_sql_with_dollar_on_start_goes_untouched(monkeypatch):
    """Значение с `$` на начале ssh_x счёл бы ссылкой на локальное окружение."""
    seen = _capture_ssh(monkeypatch)
    mod.mysql_remote_sql('$REPLACE INTO t VALUES (1)', 'prod', write=True)

    assert seen['args']['DSH_SQL'].startswith('\n')


# ————— разведка —————


def test_tables_mask_is_quoted_literal(monkeypatch):
    seen = _capture_ssh(monkeypatch, answer={'code': 0, 'output': 'orders\nusers\n', 'error': ''})

    assert mod.mysql_remote_tables('prod', like="ord'er%") == ['orders', 'users']
    assert "LIKE 'order%'" in seen['sql']       # кавычка из маски вон, маска `%` жива


def test_columns_shapes_describe_rows(monkeypatch):
    seen = _capture_ssh(monkeypatch, answer={'code': 0,
                                            'output': 'id\tint\tNO\tPRI\n'
                                                      'title\tvarchar(200)\tYES\t\n'
                                                      'short\tdate\n',
                                            'error': ''})
    got = mod.mysql_remote_columns('prod', 'заказы` x')

    assert got == [{'column': 'id', 'type': 'int', 'null': 'NO', 'key': 'PRI'},
                   {'column': 'title', 'type': 'varchar(200)', 'null': 'YES', 'key': ''},
                   {'column': 'short', 'type': 'date', 'null': '', 'key': ''}]
    assert seen['sql'] == 'DESCRIBE `заказыx`'  # имя в кавачки, обратные кавычки из него вон


def test_find_joins_table_and_column(monkeypatch):
    seen = _capture_ssh(monkeypatch, answer={'code': 0,
                                            'output': 'film\ttitle\nfilms\t\n', 'error': ''})
    got = mod.mysql_remote_find('prod', 'fil%t')

    assert got == ['film.title', 'films.']  # попадание по имени таблицы — с точкой на конце
    assert "LIKE '%filt%'" in seen['sql']   # `%` из слова — не маска: в запрос уходит имя
    assert 'information_schema.COLUMNS' in seen['sql'] and 'information_schema.TABLES' in seen['sql']


def test_recon_failure_raises_not_empty(monkeypatch):
    """Молчаливый пустой ответ на разведке хуже слова: оператор решит, что базы пусты."""
    _capture_ssh(monkeypatch, answer={'code': 1, 'output': '', 'error': 'ERROR 2002: socket'})

    with pytest.raises(RuntimeError, match='ERROR 2002'):
        mod.mysql_remote_tables('prod')


# ————— приватные мелочи, за которые наступали —————


@pytest.mark.parametrize('path, want', [
    ('.env', './.env'),
    ('.env.prod', './.env.prod'),            # имя с точкой на начале — голое, не относительный путь
    ('cfg/app.env', 'cfg/app.env'),          # со слэшем POSIX ищет сам
    ('a b.env', "'./a b.env'"),
])
def test_dot_makes_bare_names_relative(path, want):
    assert mod._dot(path) == want


def test_cd_expands_tilde_outside_quotes():
    assert mod._cd('~/app') == 'cd "$HOME/app"'
    assert mod._cd('/srv/app') == "cd /srv/app"
    assert mod._cd('a b') == "cd 'a b'"


def test_ident_strips_everything_not_name():
    assert mod._ident("заказ`orders`1-x'; DROP t--") == 'заказorders1xDROPt'


# ————— подставные —————


def _capture_ssh(monkeypatch, answer=None):
    """`ssh_x`-подставка: журнал последнего вызова + готовый ответ (успех по умолчанию)."""
    seen = {'script': [], 'args': {}, 'quiet': None, 'target': None, 'sql': ''}
    answer = answer or {'code': 0, 'output': '', 'error': ''}

    def fake(target, script, *, args=None, quiet=None, **kw):
        seen.update(target=target, script=list(script), args=dict(args or {}), quiet=quiet)
        seen['sql'] = (args or {}).get('DSH_SQL', '')
        return dict(answer)

    monkeypatch.setattr(mod, 'ssh_x', fake)
    return seen
