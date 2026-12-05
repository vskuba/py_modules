"""`mysql_log_test`: журнал запросов — чистая разборка текста, база не нужна.

Стратегия офлайн: `mysql_log_line` и его помощники ничего не знают о базе —
на входе текст запроса и значения, на выходе строка. Проверяем сам текст:
что секрет закрыт меткой, что не секрет дошёл до конца строки целым, и что
форма значений (кортеж/список/словарь) на выходе осталась своей.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mysql_.mysql_log as mod

MARK = mod.MYSQL_LOG_MARK


# ————— строка целиком —————


def test_line_without_args_is_query_as_is():
    assert mod.mysql_log_line('SELECT 1') == '[MySQL SQL]: SELECT 1'


def test_empty_args_do_not_add_tail():
    # Пустой кортеж ложен — хвоста `| Args:` не будет, и это намеренно.
    assert mod.mysql_log_line('SELECT 1', ()) == '[MySQL SQL]: SELECT 1'


def test_never_raises_on_weird_input():
    # Журнал обязан печатать при любом входе: тут и None, и не-строка запросом.
    assert mod.mysql_log_line(None, None) == '[MySQL SQL]: None'
    line = mod.mysql_log_line('SELECT %s', ({'a': 1},))
    assert line.startswith('[MySQL SQL]: SELECT %s | Args: ')


# ————— секреты по имени столбца —————


def test_set_password_masked_other_value_visible():
    line = mod.mysql_log_line('UPDATE users SET password = %s WHERE id = %s',
                              ('hunter2', 7))
    assert 'hunter2' not in line
    assert MARK in line
    assert '7' in line


def test_insert_maps_values_by_column_list():
    line = mod.mysql_log_line('INSERT INTO users (id, api_key, name) VALUES (%s, %s, %s)',
                              (5, 'tok-secret', 'bob'))
    assert 'tok-secret' not in line
    assert MARK in line
    assert "'bob'" in line


def test_insert_multirow_cycles_columns():
    # Пачка `VALUES (%s,%s),(%s,%s)` — столбцы повторяются по кругу.
    line = mod.mysql_log_line('INSERT INTO t (id, password) VALUES (%s, %s), (%s, %s)',
                              (1, 'p1', 2, 'p2'))
    assert 'p1' not in line and 'p2' not in line
    assert line.count(MARK) == 2


def test_on_duplicate_tail_named_from_its_own_text():
    # `%s` после `ON DUPLICATE` не из списка столбцов — имя берётся из текста
    # прямо перед ним, и `token` всё равно узнаётся как секрет.
    line = mod.mysql_log_line('INSERT INTO t (id, name) VALUES (%s, %s)'
                              ' ON DUPLICATE KEY UPDATE token = %s',
                              (1, 'note', 'abcd'))
    assert 'abcd' not in line
    assert MARK in line


def test_dict_args_masked_by_key_name():
    safe = mod.mysql_log_args('UPDATE t SET x = 1', {'password': 'x1', 'id': 4})
    assert safe == {'password': MARK, 'id': 4}


def test_secret_column_empty_stays_empty():
    # «Не доехало» и «не показываем» — разные вещи: пустое не прячут.
    line = mod.mysql_log_line('UPDATE t SET password = %s WHERE id = %s', ('', 9))
    assert MARK not in line
    assert "''" in line


def test_bytes_under_secret_column_masked():
    safe = mod.mysql_log_args('INSERT INTO t (proxy_password) VALUES (%s)',
                              (b'token-bytes',))
    assert safe == (MARK,)


# ————— содержимое чистят общие правила logging_secret —————


def test_url_password_scrubbed_in_ordinary_value():
    # Столбец не секретный, но пароль в строке подключения вырезается по содержимому.
    assert mod.mysql_log_args('SELECT 1', 'socks5://user:pw@host') == 'socks5://user:' + MARK + '@host'


def test_json_pair_inside_value_scrubbed():
    line = mod.mysql_log_line('UPDATE t SET config = %s',
                              ('{"api_password": "s3cr3t", "host": "h"}',))
    assert 's3cr3t' not in line
    assert MARK in line


def test_plain_values_pass_through_untouched():
    line = mod.mysql_log_line('SELECT 1 FROM t WHERE name LIKE %s AND n > %s',
                              ('a%', 5))
    assert "'a%'" in line and '5' in line and MARK not in line


def test_form_of_args_is_kept():
    assert isinstance(mod.mysql_log_args('SELECT a = %s', ('x',)), tuple)
    assert isinstance(mod.mysql_log_args('SELECT a = %s', ['x']), list)


def test_bytes_under_plain_column_stay_bytes():
    safe = mod.mysql_log_args('INSERT INTO t (data) VALUES (%s)', (b'plain',))
    assert safe == (b'plain',)


# ————— имена столбцов: секрет или нет —————


def test_secret_name_by_substring():
    for name in ('password', 'u.password', 'api_key', 'password_hash', '`secret`',
                 'user_token', 'auth_token'):
        assert mod.mysql_log_secret(name), name
    for name in ('login', 'note', 'title', '', None):
        assert not mod.mysql_log_secret(name), name
