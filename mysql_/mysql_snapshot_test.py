"""`mysql_snapshot_test`: срезы таблиц и их сверка — база подменена, разбираем вывод.

Стратегия офлайн: три двери наружу — своя база (`mysql_query_run`), чужая
команда (`subprocess.run`) и файл (`@путь`); все подменены. Сборка запроса,
разбор TSV с base64, приведение ссылок и осмотр формы — чистая логика модуля,
её и проверяем по результату.
"""
import base64
import json
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_snapshot as mod


def _b64(value):
    return base64.b64encode(str(value).encode('utf-8')).decode()


# ————— запрос среза —————


def test_key_or_refuse():
    """Без ключа срез бессмыслен: по автономерам чужая база не совпадёт ни с одной строкой."""
    with pytest.raises(RuntimeError, match='нужен ключ'):
        mod.mysql_snapshot_sql('steps', '  , ')

    assert mod._key_fields('workflow_id, position') == ['workflow_id', 'position']


def test_sql_carries_ids_out_of_body_and_key_in_char30():
    sql = mod.mysql_snapshot_sql('steps', 'name', where="state = 'ok'",
                                 columns=('id', 'name', 'metadata'))

    assert 'SET SESSION group_concat_max_len' in sql      # молчаливый обрез тела хуже отказа
    assert 'CONCAT_WS(CHAR(30), IFNULL(CAST(`name` AS CHAR), CHAR(0)))' in sql
    assert "'name', `name`, 'metadata', `metadata`" in sql
    assert "'id', `id`" not in sql                       # автономер в теле — различие в каждой строке
    assert "WHERE state = 'ok'" in sql


def test_sql_names_come_from_own_schema(tmp_path, monkeypatch):
    seen = []

    def fake_run(sql, params=None):
        seen.append((sql, params))
        return {'rows': [{'nm': 'id'}, {'nm': 'title'}]}

    monkeypatch.setattr('mysql_.mysql_query.mysql_query_run', fake_run)
    sql = mod.mysql_snapshot_sql('films', 'id')

    assert "'title', `title`" in sql and "'id', `id`" not in sql
    assert seen[0][1] == ('films',)                      # имя — параметром, не доводом


def test_sql_refuses_unknown_table(monkeypatch):
    monkeypatch.setattr('mysql_.mysql_query.mysql_query_run',
                        lambda sql, params=None: {'rows': []})

    with pytest.raises(RuntimeError, match='не знает таблицы'):
        mod.mysql_snapshot_sql('нет_такой', 'id')


# ————— снятие и разбор —————


def test_take_reads_own_db_rows_apart(monkeypatch):
    def fake_run(sql, params=None):
        assert sql == 'SELECT * FROM `steps` WHERE state = %s'.replace('%s', "'ok'")
        return {'rows': [{'id': 7, 'name': 'shag', 'meta': None}]}

    monkeypatch.setattr('mysql_.mysql_query.mysql_query_run', fake_run)
    got = mod.mysql_snapshot_take('steps', 'name', where="state = 'ok'")

    assert got['rows'] == {'shag': {'name': 'shag', 'meta': None}}   # id вне тела — он у баз свой
    assert got['ids'] == {7: 'shag'}


def test_take_from_preset_file(tmp_path):
    """`@файл` — безопасный путь для базы за семью дверями; мусор в строке не роняет срез."""
    body = _b64(json.dumps({'name': 'a', 'n': 1}, ensure_ascii=False))
    good = f"5\t{_b64('kluch')}\t{body}"
    wrapped_body = _b64(json.dumps({'z': 'длинный текст'}, ensure_ascii=False))
    wrapped_body = wrapped_body[:20] + '\\n' + wrapped_body[20:]  # перенос TO_BASE64 как литерал
    wrapped = f"6\t{_b64('k1\x1ek2')}\t{wrapped_body}"
    file = tmp_path / 'срез.tsv'
    file.write_text('\n'.join([good, wrapped, 'мусор-без-табов', '9\t10']),
                    encoding='utf-8')

    got = mod.mysql_snapshot_take('steps', 'name', source=f'@{file}')

    assert got['rows']['kluch'] == {'name': 'a', 'n': 1}
    assert got['rows']['k1 / k2'] == {'z': 'длинный текст'}   # разделитель ключа — ` / `
    assert got['ids'] == {5: 'kluch', 6: 'k1 / k2'}           # битые строки пропущены, не брошены


def test_take_broken_body_goes_under_service_key(tmp_path):
    file = tmp_path / 'срез.tsv'
    file.write_text(f"1\t{_b64('k')}\t{_b64('не json')}", encoding='utf-8')

    assert mod.mysql_snapshot_take('t', 'k', source=f'@{file}')['rows'] == \
        {'k': {'_raw': 'не json'}}


def test_take_silent_source_raises(monkeypatch):
    class Done:
        returncode, stdout, stderr = 1, '', 'ssh: порт закрыт'

    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **kw: Done())

    with pytest.raises(RuntimeError, match='источник не ответил'):
        mod.mysql_snapshot_take('steps', 'name', source='ssh prod mysql -e ...')


def test_unb64_survives_both_wraps():
    """`TO_BASE64` переносит каждые 76 знаков, а в TSV перенос приезжает литералом `\\n`."""
    payload = _b64('текст ' * 30)
    assert mod._unb64('\n'.join(payload[i:i + 16] for i in range(0, len(payload), 16))) \
        == 'текст ' * 30
    assert mod._unb64(payload[:20] + '\\n' + payload[20:]) == 'текст ' * 30


# ————— сверка —————


def test_diff_missing_rows_and_changed_fields():
    left = {'rows': {'aa': {'x': 1}, 'bb': {'x': 1}}, 'ids': {}}
    right = {'rows': {'bb': {'x': '1'}, 'cc': {'x': 9}}, 'ids': {}}   # 1 против '1' — одно и то же

    found = mod.mysql_snapshot_diff(left, right)

    assert [(one['key'], one['kind']) for one in found] == \
        [('aa', 'only_left'), ('cc', 'only_right')]        # строка 'bb' совпала по смыслу


def test_diff_changed_field_carries_both_values():
    left = {'rows': {'aa': {'title': 'раз'}}, 'ids': {}}
    right = {'rows': {'aa': {'title': 'два'}}, 'ids': {}}

    assert mod.mysql_snapshot_diff(left, right) == \
        [{'key': 'aa', 'field': 'title', 'left': 'раз', 'right': 'два', 'kind': 'changed'}]


def test_diff_resolves_refs_before_comparing():
    """Номера строк у баз свои: без приведения каждая ссылка дала бы ложное различие."""
    left = {'rows': {'shag': {'data': 'ссылка _11_result'}}, 'ids': {11: 'поле'}}
    right = {'rows': {'shag': {'data': 'ссылка _42_result'}}, 'ids': {42: 'поле'}}

    assert mod.mysql_snapshot_diff(left, right, refs=('data',)) == []
    assert mod.mysql_snapshot_diff(left, right) != []      # без refs то же самое — ложь


def test_diff_unknown_id_marks_question():
    got = mod._refs_resolve({'rows': {'к': {'f': '_99_result'}}, 'ids': {1: 'и'}}, ('f',))

    assert '«?»' in got['к']['f']


# ————— отчёт словами —————


def test_format_equal_and_marked_difference():
    assert mod.mysql_snapshot_format([]) == 'совпадают полностью'

    said = mod.mysql_snapshot_format(
        [{'key': 'шаг', 'field': '', 'left': '', 'right': None, 'kind': 'only_left'}])
    assert '── шаг' in said and 'только в «левая»' in said
    assert 'строк с различиями: 1' in said


def test_format_cuts_long_values_saying_the_size():
    long = 'д' * 90
    said = mod.mysql_snapshot_format(
        [{'key': 'к', 'field': 'f', 'left': long, 'right': None, 'kind': 'changed'}])

    assert f'… ({len(long)} зн)' in said
    assert long not in said
    assert long in mod.mysql_snapshot_format(
        [{'key': 'к', 'field': 'f', 'left': long, 'right': None, 'kind': 'changed'}],
        full=True)


# ————— осмотр формы —————


def _snap(*bodies):
    return {'rows': {f'к{i}': {'meta': b} for i, b in enumerate(bodies)}}


def test_shape_flags_type_conflict_not_absence():
    """Отсутствие пути — норма разных шагов, а разнотипица одного пути — находка."""
    found = mod.mysql_snapshot_shape(
        _snap({'a': {'b': 1}}, {'a': {'b': 'текст'}}, {'c': 1}))

    assert [(one['kind'], one['path']) for one in found] == [('conflict', '$.a.b')]
    assert found[0]['types'] == {'INTEGER': ['к0'], 'STRING': ['к1']}


def test_shape_marks_swallowed_strings_only():
    found = mod.mysql_snapshot_shape(
        _snap('{"blob": "{\\"k\\": 1}", "gluboko": {"x": {"y": 1}}}'))

    assert [one['path'] for one in found] == ['$.blob']   # строка, а внутри JSON
    walked = mod.mysql_snapshot_shape(_snap({'gluboko': {'x': 'текст'}}))
    assert walked == []                                   # один вид пути — не разнотипица


def test_shape_walk_respects_depth_limit():
    kinds = {}
    mod._shape_walk({'a': {'b': {'c': 1}}}, 'meta', '$', 'к0', 2, kinds, {})

    assert set(path for _, path in kinds) == {'$.a', '$.a.b'}   # $.a.b.c уже за глубиной


def test_shape_format_names_suspicion():
    assert 'форма ровная' in mod.mysql_snapshot_shape_format([])

    said = mod.mysql_snapshot_shape_format(
        [{'kind': 'conflict', 'field': 'meta', 'path': '$.a.b',
          'types': {'INTEGER': ['к1', 'к2'], 'STRING': ['к3']}, 'keys': []},
         {'kind': 'swallowed', 'field': 'meta', 'path': '$.blob', 'types': {},
          'keys': ['к9']}])

    assert 'meta.a.b: виды значений не сходятся' in said
    assert 'meta.blob: строка, а внутри JSON' in said
    assert 'мест с подозрением: 2' in said


def test_keys_show_counts_the_tail():
    assert mod._keys_show(['а', 'б', 'в'], ['а']) == 'а и ещё 2'
    assert mod._keys_show(['а'], ['а']) == 'а'


# ————— виды значений —————


def test_json_kind_uses_mysql_words_and_bool_first():
    """Слова те же, что у `JSON_TYPE`, и bool проверяется до int: он его наследник."""
    assert mod._json_kind(True) == 'BOOLEAN'
    assert mod._json_kind(1) == 'INTEGER'
    assert mod._json_kind(None) == 'NULL'
    assert mod._json_kind({'a': 1}) == 'OBJECT'
    assert mod._json_kind([1]) == 'ARRAY'
