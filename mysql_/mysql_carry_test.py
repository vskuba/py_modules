"""`mysql_carry_test`: перенос строк между базами — база подставлена, SQL проверяем текстом.

Стратегия офлайн: `mysql_source_rows`/`mysql_source_json`/`mysql_source_ask` —
единственные места, где модуль трогает базу; подменяем их словарём ответов.
Вся остальная работа — разбор столбцов, перевод связей, сборка `INSERT …
WHERE NOT EXISTS` — чистая логика, её и проверяем по результату, а не по тому,
что мок вызывался.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_carry as mod


# ————— план без связей —————


def test_plan_skips_id_and_builds_not_exists(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id', 'title'],
           rows=[{'id': 1, 'unique_id': 'u1', 'title': 'Раз'}])

    plan = mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id')

    assert plan['carried'] == 1
    assert plan['lost'] == []
    assert plan['columns'] == ['unique_id', 'title']
    sql = plan['sql']
    assert 'INSERT INTO `fact` (`unique_id`, `title`)' in sql
    assert "'u1', 'Раз'" in sql
    # ⚠ Обёртка `(SELECT * FROM t) x` — чтобы MySQL не сказал «target table».
    assert 'WHERE NOT EXISTS (SELECT 1 FROM (SELECT * FROM `fact`) x' in sql
    assert "x.`unique_id` = 'u1'" in sql


def test_where_and_chunk_reach_the_source(tmp_path, monkeypatch):
    calls = _fakes(monkeypatch, columns=['id', 'unique_id'], rows=[])

    mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id', where='active = 1', chunk='7')

    said = ' '.join(sql for _, sql in calls)
    assert 'WHERE active = 1' in said
    assert 'LIMIT 7' in said  # строковый chunk приводится к числу


def test_empty_source_gives_empty_plan(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id'], rows=[])

    plan = mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id')

    assert plan['carried'] == 0 and plan['sql'] == ''


# ————— отказы: опечатка и неуникальный ключ не должны проходить молча —————


def test_no_columns_raises(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=[])
    with pytest.raises(RuntimeError, match='столбцов не видно'):
        mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id')


def test_key_absent_raises(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'title'])
    with pytest.raises(RuntimeError, match='естественного ключа'):
        mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id')


def test_unknown_translate_column_raises(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id'])
    with pytest.raises(RuntimeError, match='перевод назван для столбцов'):
        mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id',
                        translate=[('ghost_id', 'companion', 'unique_id')])


def test_non_unique_key_raises(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'code'], unique=False)
    with pytest.raises(RuntimeError, match='нет уникального индекса'):
        mod.mysql_carry('fact', 'SRC', 'TGT', 'code')


# ————— перевод связей —————


def test_link_translates_to_target_ids(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id', 'companion_id'],
           rows=[{'id': 1, 'unique_id': 'u1', 'companion_id': 42}],
           here=[('42', 'cu-A')], there=[('9', 'cu-A')])

    plan = mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id',
                           translate=[('companion_id', 'companion', 'unique_id')])

    assert plan['carried'] == 1
    assert ', 9' in plan['sql']  # номер получателя, а не источника
    assert '42' not in plan['sql']


def test_link_without_match_is_lost(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id', 'companion_id'],
           rows=[{'id': 1, 'unique_id': 'u1', 'companion_id': 42}],
           here=[('42', 'cu-A')], there=[('9', 'cu-B')])

    plan = mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id',
                           translate=[('companion_id', 'companion', 'unique_id')])

    assert plan['carried'] == 0
    assert plan['lost'] == [{'row': {'unique_id': 'u1'},
                             'why': 'companion_id = 42: у получателя такой записи нет'}]


def test_null_link_travels_unchanged(tmp_path, monkeypatch):
    _fakes(monkeypatch, columns=['id', 'unique_id', 'companion_id'],
           rows=[{'id': 1, 'unique_id': 'u1', 'companion_id': None}],
           here=[('42', 'cu-A')], there=[('9', 'cu-A')])

    plan = mod.mysql_carry('fact', 'SRC', 'TGT', 'unique_id',
                           translate=[('companion_id', 'companion', 'unique_id')])

    assert plan['carried'] == 1
    assert 'NULL' in plan['sql']


def test_translation_keeps_only_common_keys(tmp_path, monkeypatch):
    maps = _translation_via(monkeypatch, here=[('1', 'a'), ('2', 'b')],
                            there=[('7', 'a'), ('8', 'c')])
    assert maps == {'1': '7'}


def test_translated_helpers():
    ready, why = mod._translated({'c': None}, {'c': {'1': '2'}})
    assert why == '' and ready == {'c': None}

    ready, why = mod._translated({'c': '5'}, {'c': {'5': '7'}})
    assert why == '' and ready['c'] == 7 and isinstance(ready['c'], int)

    ready, why = mod._translated({'c': 5}, {'c': {'9': '7'}})
    assert ready == {} and why == 'c = 5: у получателя такой записи нет'


# ————— значения в SQL —————


def test_insert_escapes_quotes_and_keeps_null():
    sql = mod._insert('t', ['a', 'b'], {'a': "o'ne", 'b': None}, 'a')
    assert "'o\\'ne'" in sql  # экранирует pymysql, а не наш `.replace`
    assert 'NULL' in sql


# ————— применение и отчёт —————


def test_apply_without_sql_says_nothing(monkeypatch):
    assert mod.mysql_carry_apply({'sql': ''}, 'TGT') == {'applied': False,
                                                         'said': 'переносить нечего'}


def test_apply_passes_once_and_reports(monkeypatch):
    seen = []

    def ask(source, sql, **kw):
        seen.append((source, sql))
        return {'ok': True, 'out': '', 'said': ''}

    monkeypatch.setattr(mod, 'mysql_source_ask', ask)
    got = mod.mysql_carry_apply({'sql': 'INSERT 1; INSERT 2;'}, 'TGT')

    assert got == {'applied': True, 'said': 'записано'}
    assert seen == [('TGT', 'INSERT 1; INSERT 2;')]  # одной подачей


def test_apply_failure_keeps_what_base_said(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda source, sql, **kw: {'ok': False, 'out': '', 'said': 'ERROR 1062'})
    assert mod.mysql_carry_apply({'sql': 'X'}, 'TGT') == {'applied': False,
                                                          'said': 'ERROR 1062'}


def test_format_lists_losses_with_cap():
    plan = {'carried': 12, 'columns': ['a', 'b', 'c'],
            'lost': [{'row': {'k': i}, 'why': 'x'} for i in range(12)]}
    said = mod.mysql_carry_format(plan)

    assert 'Поедет строк: 12. Столбцов: 3 (без `id`).' in said
    assert 'Не поедет — связь не перевелась: 12' in said
    assert '… и ещё 2' in said


def test_format_quiet_when_nothing_lost():
    said = mod.mysql_carry_format({'carried': 2, 'columns': ['a'], 'lost': []})
    assert 'Поедет строк: 2' in said
    assert '⚠⚠' not in said


# ————— CLI —————


def test_cli_default_does_not_write(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['x', 'fact', '--source', 's', '--target', 't',
                                      '--key', 'k'])
    monkeypatch.setattr(mod, 'mysql_carry', lambda *a, **kw: {
        'sql': 'SELECT 42', 'carried': 1, 'columns': ['k'], 'lost': []})

    def _no_write(*a, **kw):
        raise AssertionError('без --apply писать нельзя')

    monkeypatch.setattr(mod, 'mysql_carry_apply', _no_write)
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert 'SELECT 42' in out and 'не записано' in out


def test_cli_bad_link_format_exits_two(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['x', 'fact', '--source', 's', '--target', 't',
                                      '--key', 'k', '--translate', 'bad'])
    assert mod.main() == 2
    assert 'столбец:таблица:ключ' in capsys.readouterr().out


def test_cli_runtime_error_exits_two(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['x', 'fact', '--source', 's', '--target', 't',
                                      '--key', 'k'])

    def boom(*a, **kw):
        raise RuntimeError('база молчит')

    monkeypatch.setattr(mod, 'mysql_carry', boom)
    assert mod.main() == 2
    assert 'база молчит' in capsys.readouterr().out


# ————— помощники —————


def _fakes(monkeypatch, columns, rows=(), unique=True, here=(), there=()):
    """База-подставка: ответы по узнаваемому куску запроса; возвращает журнал вызовов."""
    calls = []
    table = {'columns': columns, 'rows': rows, 'unique': unique,
             'here': here, 'there': there}

    def rows_fake(source, sql, what='', **kw):
        calls.append((source, sql))
        if 'information_schema.COLUMNS' in sql:
            return [(one,) for one in table['columns']]
        if 'information_schema.STATISTICS' in sql:
            return [('1',)] if table['unique'] else [('0',)]
        return table['here'] if source == 'SRC' else table['there']

    def json_fake(source, sql, what='', **kw):
        calls.append((source, sql))
        return table['rows']

    monkeypatch.setattr(mod, 'mysql_source_rows', rows_fake)
    monkeypatch.setattr(mod, 'mysql_source_json', json_fake)

    return calls


def _translation_via(monkeypatch, here, there):
    monkeypatch.setattr(mod, 'mysql_source_rows',
                        lambda source, sql, what='', **kw:
                        here if source == 'SRC' else there)

    return mod._translation('SRC', 'TGT', 'companion', 'unique_id')
