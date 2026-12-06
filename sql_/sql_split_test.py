"""Тесты `sql_split`: разбиение файла SQL на команды и маскирование содержимого.

Разбор — чистый текст, ни сети, ни базы: проверяются границы команд (`;` внутри
строк, имён и комментариев), экранирование парой `\\'`, выбрасывание комментариев
и сохранение номеров строк в маске.
"""
from sql_.sql_split import sql_split_masked, sql_split_statements


# ————— разбиение на команды —————

def test_plain_statements_split_on_semicolon():
    """Обычные `;` режут; команда без завершающей `;` тоже возвращается."""
    assert sql_split_statements('SELECT 1; SELECT 2') == ['SELECT 1', 'SELECT 2']
    assert sql_split_statements('SELECT 1; SELECT 2;') == ['SELECT 1', 'SELECT 2']
    assert sql_split_statements('  SELECT   1 ;\n SELECT 2') == ['SELECT   1', 'SELECT 2']


def test_empty_and_separator_only_input_yield_nothing():
    """Пусто, `None` и голые `;` — пустой список, мусорных команд нет."""
    assert sql_split_statements('') == []
    assert sql_split_statements(None) == []
    assert sql_split_statements(';;;') == []
    assert sql_split_statements('  ; \n ;') == []


def test_semicolon_inside_string_value_is_not_a_separator():
    """`;` в литерале — текст значения: команда одна, литерал цел."""
    sql = "INSERT INTO t VALUES ('a;b; c'); SELECT 2"
    assert sql_split_statements(sql) == ["INSERT INTO t VALUES ('a;b; c')", 'SELECT 2']


def test_semicolon_inside_identifier_and_double_quotes_is_not_a_separator():
    """Обратные кавычки и `"` — тоже куски: `;` внутри них не граница."""
    assert sql_split_statements('SELECT `a;b` FROM t; SELECT 2') == \
        ['SELECT `a;b` FROM t', 'SELECT 2']
    assert sql_split_statements('SELECT "a;b" AS x; SELECT 2') == \
        ['SELECT "a;b" AS x', 'SELECT 2']


def test_escaped_quote_does_not_close_string():
    """Пара `\\'` — экранированный знак, строка открыта дальше: `;` в ней — текст."""
    out = sql_split_statements(r"INSERT INTO t VALUES ('it\'s; hot'); SELECT 2")
    assert out == [r"INSERT INTO t VALUES ('it\'s; hot')", 'SELECT 2']
    out = sql_split_statements(r'SELECT "a\"b;c"; SELECT 2')
    assert out == [r'SELECT "a\"b;c"', 'SELECT 2']


def test_escaped_backslash_closes_string_on_schedule():
    """`\\\\` съедает сам себя: следующая кавычка строку закрывает, а не открывает."""
    sql = r"SELECT 'a\\'; SELECT 2"
    assert sql_split_statements(sql) == [r"SELECT 'a\\'", 'SELECT 2']


def test_line_comment_is_dropped_not_glued_to_statement():
    """Шапка `--` — не команда и не часть команды: `;` в ней не разделитель."""
    assert sql_split_statements('-- seed; делает выгрузка\nSELECT 1;') == ['SELECT 1']
    assert sql_split_statements('SELECT a -- note;\nFROM t;') == ['SELECT a \nFROM t']


def test_hash_comment_to_end_of_line():
    """`#` — комментарий до перевода строки; `;` после него — настоящая граница."""
    assert sql_split_statements('SELECT 1 # tag; x\n; SELECT 2') == ['SELECT 1', 'SELECT 2']


def test_comment_only_input_returns_no_commands():
    """Файл из одной шапки — ноль команд, а не одна пустая."""
    assert sql_split_statements('-- только шапка, ничего полезного') == []
    assert sql_split_statements('-- a\n# b\n;') == []


def test_dashes_inside_string_do_not_start_comment():
    """`--` внутри литерала — текст промпта, а не комментарий: строка видна целиком."""
    assert sql_split_statements("SELECT '--not;comment'; SELECT 2") == \
        ["SELECT '--not;comment'", 'SELECT 2']


def test_trailing_comment_after_last_semicolon_adds_nothing():
    """Комментарий после финальной `;` не порождает хвостовую «команду»."""
    assert sql_split_statements('SELECT 1; -- готово') == ['SELECT 1']


# ————— маскирование —————

def test_masked_preserves_length_and_line_numbers():
    """Маска обязана сохранять длину и переводы строк — иначе номера строк врут."""
    sql = "SELECT 'a\nb' FROM t; -- шапка\nSELECT 2;\n"
    masked = sql_split_masked(sql)
    assert len(masked) == len(sql)
    assert masked.count('\n') == sql.count('\n')


def test_masked_blinds_string_body_but_keeps_semicolon_outside():
    """Снаружи остаётся синтаксис: `;`-разделитель виден, тело литерала — `X`."""
    masked = sql_split_masked("INSERT INTO t VALUES ('a;b'); SELECT 2")
    assert masked == "INSERT INTO t VALUES ('XXX'); SELECT 2"
    assert masked.count(';') == 1


def test_masked_blinds_comment_but_not_the_newline():
    """Комментарий гасится весь, включая `--` и апострофы прозы; строка на месте."""
    sql = "-- it's fine; ok\nSELECT 1; SELECT 2"
    masked = sql_split_masked(sql)
    assert masked == 'X' * len('-- it\'s fine; ok') + '\nSELECT 1; SELECT 2'
    assert masked.count('\n') == 1


def test_dashes_inside_string_do_not_blind_the_tail():
    """`--` внутри текста промпта не комментарий: `;` после литерала обязана светиться."""
    masked = sql_split_masked("INSERT INTO t VALUES ('--fake;'); SELECT 2")
    assert '; SELECT 2' in masked
    assert masked.count(';') == 1


def test_masked_keeps_escaped_pair_blinded_and_quote_later_real():
    """Пара `\\'` гасится двумя `X`, а закрывающая кавычка остаётся кавычкой."""
    masked = sql_split_masked(r"SELECT 'a\'b; c' FROM t; SELECT 2")
    assert masked == r"SELECT 'XXXXXXX' FROM t; SELECT 2"
    assert masked.count(';') == 1


def test_backslash_continuation_inside_string_keeps_line_count():
    """Продолжение строки (обратный слэш + перевод) внутри литерала строку не теряет."""
    sql = "SELECT 'abc" + '\\' + "\ndef' FROM t; SELECT 2"
    masked = sql_split_masked(sql)
    assert masked == "SELECT 'XXXX\nXXX' FROM t; SELECT 2"
    assert masked.count('\n') == sql.count('\n')
