"""Тесты `sql_align`: сверка списков колонок INSERT/SELECT внутри одного файла.

Инструмент судит текст `.py` файлов, поэтому тесты пишут поддельные модули в
`tmp_path` и зовут `sql_align` по этому каталогу: ни сети, ни базы — чистый
разбор литералов. Отдельными тестами — то, что сверяется молча (выражения,
разная длина), и фильтр по таблице.
"""
import pytest

from sql_.sql_align import sql_align


def _scan(tmp_path, src, **kwargs):
    """Поддельный модуль с запросами — и сверка по каталогу из одного файла."""
    (tmp_path / 'mod.py').write_text(src, encoding='utf-8')
    return sql_align(str(tmp_path), **kwargs)


# ————— согласованные случаи: сверка обязана молчать —————

def test_consistent_lists_report_nothing(tmp_path):
    src = """
SAVE = 'INSERT INTO snapshot (at, price, cnt) VALUES (%s, %s, %s)'
LOAD = 'SELECT at, price, cnt FROM snapshot'
"""
    assert _scan(tmp_path, src) == []


def test_shorter_select_is_normal_reading_not_mismatch(tmp_path):
    """`SELECT` половины колонок — штатное чтение подзадачей, не расхождение."""
    src = """
SAVE = 'INSERT INTO t (a, b, c) VALUES (%s, %s, %s)'
READ = 'SELECT a, b FROM t'
"""
    assert _scan(tmp_path, src) == []


def test_select_with_expressions_is_left_alone(tmp_path):
    """`COUNT(*)` и алиасы — не список колонок: сверять нечего, молчание."""
    src = """
SAVE = 'INSERT INTO t (a, b) VALUES (%s, %s)'
STAT = 'SELECT COUNT(*), b FROM t'
"""
    assert _scan(tmp_path, src) == []


def test_subquery_inside_columns_is_not_a_column_list(tmp_path):
    """Жадный захват не должен судить список с подзапросом внутри."""
    src = """
SAVE = 'INSERT INTO t (a, b) VALUES (%s, %s)'
READ = 'SELECT (SELECT x FROM u), b FROM t'
"""
    assert _scan(tmp_path, src) == []


def test_function_in_values_is_not_counted_by_comma(tmp_path):
    """`now()` внутри `VALUES` — делёж по запятой врёт: плейсхолдеры не сверяем."""
    src = "SAVE = 'INSERT INTO t (a, b) VALUES (%s, now())'\n"
    assert _scan(tmp_path, src) == []


def test_non_utf8_files_are_skipped_without_crash(tmp_path):
    """Бинарный огрызок не роняет обход; соседний нормальный файл судится."""
    (tmp_path / 'binary.py').write_bytes(b'\xff\xfe INSERT INTO t (a) VALUES (%s) ')
    (tmp_path / 'mod.py').write_text("SAVE = 'INSERT INTO t (a, b) VALUES (%s)'\n",
                                     encoding='utf-8')
    hits = sql_align(str(tmp_path))
    assert [hit['kind'] for hit in hits] == ['placeholders']
    assert hits[0]['file'] == tmp_path / 'mod.py'


# ————— расхождения: сверка обязана говорить —————

def test_column_swapped_out_reported_missing_and_extra(tmp_path):
    """Забыли переименовать колонку в `SELECT` — названы обе стороны расхождения."""
    src = """
SAVE = 'INSERT INTO snapshot (at, price, cnt) VALUES (%s, %s, %s)'
READ = 'SELECT at, price, kind FROM snapshot'
"""
    hits = _scan(tmp_path, src)
    assert [(hit['table'], hit['kind']) for hit in hits] == \
        [('snapshot', 'missing'), ('snapshot', 'extra')]
    assert 'cnt' in hits[0]['detail'] and 'kind' in hits[1]['detail']


def test_same_columns_reordered_reported_as_order(tmp_path):
    """Тот же набор в другом порядке — тихий сдвиг чтения по индексу: это находка."""
    src = """
SAVE = 'INSERT INTO t (a, b, c) VALUES (%s, %s, %s)'
READ = 'SELECT a, c, b FROM t'
"""
    hits = _scan(tmp_path, src)
    assert [hit['kind'] for hit in hits] == ['order']


def test_placeholder_count_mismatch_reported(tmp_path):
    """Счёт `%s` расходится со списком колонок — запрос падает на живой базе."""
    hits = _scan(tmp_path, "SAVE = 'INSERT INTO t (a, b) VALUES (%s)'\n")
    assert [hit['kind'] for hit in hits] == ['placeholders']
    assert hits[0]['table'] == 't'


def test_two_inserts_of_same_table_are_compared(tmp_path):
    """Второй `INSERT` той же таблицы потерял колонку — находка и про него."""
    src = """
SAVE = 'INSERT INTO t (a, b) VALUES (%s, %s)'
BACKUP = 'INSERT INTO t (a, z) VALUES (%s, %s)'
"""
    hits = _scan(tmp_path, src)
    assert [hit['kind'] for hit in hits] == ['missing', 'extra']


def test_split_literal_columns_are_joined_before_parsing(tmp_path):
    """Запрос, склеенный из литералов (`+` или рядом), судится как целый."""
    hits = _scan(tmp_path, "SAVE = 'INSERT INTO t (a, ' + 'b) VALUES (%s)'\n")
    assert [hit['kind'] for hit in hits] == ['placeholders']
    hits = _scan(tmp_path, "SAVE = 'INSERT INTO t (a, ' 'b) VALUES (%s)'\n")
    assert [hit['kind'] for hit in hits] == ['placeholders']


def test_backticks_and_table_name_case_do_not_hide_the_pair(tmp_path):
    """Кавычки и регистр имени таблицы — косметика: пара всё равно сходится."""
    src = """
SAVE = 'INSERT INTO `Snap` (`a`, `b`) VALUES (%s, %s)'
READ = 'SELECT b, a FROM snap'
"""
    hits = _scan(tmp_path, src)
    assert [(hit['table'], hit['kind']) for hit in hits] == [('snap', 'order')]


def test_table_filter_limits_findings(tmp_path):
    """`table=` оставляет находки только этой таблицы."""
    src = """
ONE = 'INSERT INTO t1 (a, b) VALUES (%s, %s)'
ONE_R = 'SELECT b, a FROM t1'
TWO = 'INSERT INTO t2 (a, b) VALUES (%s, %s)'
TWO_R = 'SELECT b, a FROM t2'
"""
    hits = _scan(tmp_path, src, table='T2')
    assert [(hit['table'], hit['kind']) for hit in hits] == [('t2', 'order')]


@pytest.mark.xfail(strict=True, reason='BUG: каноническая форма `INSERT IGNORE INTO` '
                                       'не матчится `SQL_ALIGN_INSERT` — альтернатива '
                                       'съедает либо `IGNORE`, либо `INTO`, и рассогласование '
                                       'плейсхолдеров в таких запросах молча пропускается')
def test_insert_ignore_into_is_not_blind(tmp_path):
    """`INSERT IGNORE INTO` — стандартная форма MySQL: сверять обязаны, как и `INSERT INTO`."""
    hits = _scan(tmp_path, "SAVE = 'INSERT IGNORE INTO t (a, b) VALUES (%s)'\n")
    assert [hit['kind'] for hit in hits] == ['placeholders']


@pytest.mark.xfail(strict=True, reason='BUG: фильтр `table=` не применяется к находкам '
                                       '`placeholders` — `_count` пишет их до проверки имени '
                                       'таблицы, и чужие таблицы протекают сквозь фильтр')
def test_table_filter_covers_placeholder_findings(tmp_path):
    """Обещание докстринга — «сверять только эту таблицу»: находок про `t2` быть не должно."""
    src = """
GOOD = 'INSERT INTO t1 (a, b) VALUES (%s, %s)'
BAD = 'INSERT INTO t2 (a, b) VALUES (%s)'
"""
    hits = _scan(tmp_path, src, table='t1')
    assert [hit['table'] for hit in hits] == []
