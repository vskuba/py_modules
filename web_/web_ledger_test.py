"""Тесты реестра `web_ledger`: append-only jsonl, лицо ключа, устойчивость к мусору.

Настоящий файловый журнал в tmp_path: проверяется поведение на битых строках и
последовательность seq — то, ради чего журнал задуман append-only.
"""
import json
import re

from web_ import web_ledger


def _lines(path):
    return path.read_text(encoding='utf-8').splitlines()


def _faces(path):
    return [json.loads(x) for x in _lines(path)]


# ————— запись —————

def test_put_creates_first_face_with_seq_one_and_utc_stamp(tmp_path):
    """Первая запись ключа: seq=1, at — UTC-метка, ключ внутри лица."""
    p = tmp_path / 'ledger.jsonl'
    res = web_ledger.web_ledger_put(str(p), 'vidhuky.com', {'status': 'опубліковано'})
    assert res['ok'] and res['row']['seq'] == 1
    assert re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', res['row']['at'])
    assert _faces(p) == [res['row']]


def test_put_merges_old_face_and_bumps_seq(tmp_path):
    """Обновление — новое лицо = старое + свежие поля, seq +1, старая строка цела."""
    p = tmp_path / 'ledger.jsonl'
    web_ledger.web_ledger_put(str(p), 'k', {'a': 1, 'b': 2})
    res = web_ledger.web_ledger_put(str(p), 'k', {'b': 3})
    assert res['row'] == {'a': 1, 'b': 3, 'key': 'k', 'seq': 2, 'at': res['row']['at']}
    assert len(_lines(p)) == 2 and _faces(p)[0]['b'] == 2


def test_put_without_fields_repeats_face_under_new_seq(tmp_path):
    """Полей нет — повтор лица: тот же набор, seq на единицу больше."""
    p = tmp_path / 'ledger.jsonl'
    web_ledger.web_ledger_put(str(p), 'k', {'a': 1})
    res = web_ledger.web_ledger_put(str(p), 'k')
    assert res['row']['a'] == 1 and res['row']['seq'] == 2


def test_put_on_locked_path_reports_not_raises(tmp_path):
    """Журнал — каталог: ok=False со словами ошибки, без исключения."""
    d = tmp_path / 'dir'
    d.mkdir()
    res = web_ledger.web_ledger_put(str(d), 'k')
    assert res['ok'] is False and res['rows'] == [] and res['error']


# ————— чтение —————

def test_get_missing_file_is_empty_journal_not_error(tmp_path):
    """Журнала ещё нет — пустой список, ok=True: первый прогон не exceptional."""
    res = web_ledger.web_ledger_get(str(tmp_path / 'none.jsonl'))
    assert res == {'ok': True, 'rows': [], 'error': ''}


def test_get_collapses_to_last_face_per_key(tmp_path):
    """Лицо ключа — последняя его строка; порядок строк не влияет на свёртку."""
    p = tmp_path / 'ledger.jsonl'
    web_ledger.web_ledger_put(str(p), 'a', {'v': 1})
    web_ledger.web_ledger_put(str(p), 'b', {'v': 10})
    web_ledger.web_ledger_put(str(p), 'a', {'v': 2})
    rows = web_ledger.web_ledger_get(str(p))['rows']
    assert {r['key']: r['v'] for r in rows} == {'a': 2, 'b': 10}
    assert len(rows) == 2


def test_get_by_key_and_all_rows(tmp_path):
    """key фильтрует, all_rows показывает весь журнал от старых к новым."""
    p = tmp_path / 'ledger.jsonl'
    web_ledger.web_ledger_put(str(p), 'a', {'v': 1})
    web_ledger.web_ledger_put(str(p), 'a', {'v': 2})
    assert [r['seq'] for r in
            web_ledger.web_ledger_get(str(p), key='a', all_rows=True)['rows']] == [1, 2]
    assert len(web_ledger.web_ledger_get(str(p), key='нет')['rows']) == 0


def test_get_skips_torn_garbage_and_non_records(tmp_path):
    """Мусор не прячет живое: оборванная строка, массив и словарь без key — мимо."""
    p = tmp_path / 'ledger.jsonl'
    p.write_text('{"key":"a","v":1}\n'          # живая
                 '{"ключ":"не тот"}\n'          # без key
                 '[1,2,3]\n'                    # не словарь
                 '{"key":"b","seq":1',          # оборванная
                 encoding='utf-8')
    rows = web_ledger.web_ledger_get(str(p))['rows']
    assert rows == [{'key': 'a', 'v': 1}]


def test_get_on_directory_reports_not_raises(tmp_path):
    """Путь — каталог: ok=False словами, rows пусто — журнал не должен ронять обход."""
    d = tmp_path / 'dir'
    d.mkdir()
    res = web_ledger.web_ledger_get(str(d))
    assert res['ok'] is False and res['rows'] == [] and res['error']
