"""`mysql_schema_diff_test`: сверка двух схем — база подменена, сверка и отчёт чистые.

Стратегия офлайн: `mysql_source_rows` — единственная дверь; снимок собираем из
готовых TSV-строк. Порядок тяжёлых находок, поле за полем, пустые значения в
`—` и отчёт словами — логика этого модуля, её и проверяем.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_schema_diff as mod


def _col(type_, collation='', nullable='NO', default='—', extra=''):
    return (type_, collation, nullable, default, extra)


# ————— сверка: отсутствие и расхождение полей —————


def test_same_schema_is_empty():
    one = {'columns': {'t.a': _col('int')}}
    assert mod.mysql_schema_diff(one, one) == []


def test_missing_column_reported_with_sides():
    found = mod.mysql_schema_diff({'columns': {'t.a': _col('int')}},
                                  {'columns': {}})

    assert found == [{'kind': 'columns', 'what': 'нет', 'where': 't.a',
                      'left': 'есть', 'right': 'нет'}]


def test_every_field_of_columns_becomes_own_finding():
    left = {'columns': {'t.a': _col('int', 'utf8mb4_general_ci', 'NO',
                                    '0', 'on update CURRENT_TIMESTAMP')}}
    right = {'columns': {'t.a': _col('bigint', 'utf8mb4_0900_ai_ci', 'YES',
                                     'NULL', '')}}

    found = mod.mysql_schema_diff(left, right)

    assert [(one['what'], one['where']) for one in found] == [
        ('тип', 't.a'), ('сличение', 't.a'), ('null', 't.a'),
        ('умолчание', 't.a'), ('extra', 't.a')]
    assert found[1]['left'] == 'utf8mb4_general_ci'       # сличение видно полем, а не догадкой


def test_heavy_findings_sort_first():
    """Столбец «нет» ломает запрос, недостающий индекс лишь замедляет — порядок значим."""
    left = {'columns': {'z.a': _col('int')}, 'indexes': {'z.ix': ('a', '0')}}
    right = {'columns': {'z.a': _col('bigint')}, 'indexes': {}}

    found = mod.mysql_schema_diff(left, right)

    assert [one['what'] for one in found] == ['нет', 'тип']


def test_indexes_and_keys_kinds():
    left = {'indexes': {'t.ix': ('a,b', '0')}, 'keys': {'t.fk': ('a → u.id', 'RESTRICT')}}
    right = {'indexes': {'t.ix': ('a', '1')}, 'keys': {'t.fk': ('a → u.id', 'CASCADE')}}

    found = mod.mysql_schema_diff(left, right)

    assert [(one['kind'], one['what']) for one in found] == \
        [('indexes', 'столбцы'), ('indexes', 'не-уникальный'), ('keys', 'правила')]


def test_empty_value_renders_as_dash():
    left = {'columns': {'t.a': _col('varchar(8)', '')}}
    right = {'columns': {'t.a': _col('varchar(8)', 'utf8mb4_bin')}}

    assert mod.mysql_schema_diff(left, right)[0]['left'] == '—'


# ————— снимок: разбор ответа базы —————


def test_read_groups_rows_by_name(monkeypatch):
    def fake_rows(source, sql, what='', **kw):
        if 'COLUMNS' in sql.upper():
            return [('t.a', 'int', '', 'NO', '—', ''), ('t.b', 'varchar(20)',
                                                        'utf8mb4_bin', 'YES', 'NULL', '')]
        return []

    monkeypatch.setattr(mod, 'mysql_source_rows', fake_rows)
    got = mod.mysql_schema_diff_read('docker exec -i db mysql -N base')

    assert got['columns']['t.a'] == ('int', '', 'NO', '—', '')
    assert len(got['columns']['t.b']) == 5 and got['columns']['t.b'][1] == 'utf8mb4_bin'
    assert set(got) == set(mod.MYSQL_SCHEMA_DIFF_SQL)


def test_read_propagates_refusal(monkeypatch):
    """Пустой снимок сравнился бы с полным и объявил «на проде нет ничего»."""
    def boom(*a, **kw):
        raise RuntimeError('ssh: порт закрыт')

    monkeypatch.setattr(mod, 'mysql_source_rows', boom)

    with pytest.raises(RuntimeError, match='порт закрыт'):
        mod.mysql_schema_diff_read('ssh prod mysql')


# ————— отчёт —————


def test_format_empty_says_same():
    assert mod.mysql_schema_diff_format([]) == 'Устройство баз совпадает.'


def test_format_counts_breaking_and_shows_tail():
    found = [{'kind': 'columns', 'what': 'нет', 'where': f't.c{i}',
              'left': 'есть', 'right': 'нет'} for i in range(5)]
    found.append({'kind': 'indexes', 'what': 'столбцы', 'where': 't.ix',
                  'left': 'a', 'right': 'a,b'})

    said = mod.mysql_schema_diff_format(found, show=3)

    assert 'Расхождений: 6' in said and 'ломающих запрос: 5' in said
    assert '── columns' in said
    assert 'и ещё 3' in said                       # потолок + честный хвост


def test_format_line_carries_both_values():
    said = mod.mysql_schema_diff_format(
        [{'kind': 'columns', 'what': 'сличение', 'where': 't.title',
          'left': 'utf8mb4_general_ci', 'right': 'utf8mb4_0900_ai_ci'}])

    assert 'сличение' in said and 't.title' in said
    assert 'utf8mb4_general_ci │ utf8mb4_0900_ai_ci' in said
