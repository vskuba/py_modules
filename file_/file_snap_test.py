"""Тесты `file_snap`: снимок таблицы «ключ→значение» и дифф против прошлого захода.

Всё в `tmp_path`: JSON пишется настоящий, `.bak` проверяется на месте. Сеть и
базы не нужны — память модуля и есть файл. Один известный баг помечен xfail:
ветка ошибки save обращается к `tmp` до его создания.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import file_.file_snap as mod
from file_.file_snap import file_snap_diff, file_snap_load, file_snap_save

REPO = Path(__file__).resolve().parents[1]

ISO = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')


def _raw(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


# ————— save / load —————

def test_file_snap_save_writes_table_and_timestamp(tmp_path):
    """Файл — JSON с saved_at и таблицей; не-строки в значениях становятся строками."""
    path = str(tmp_path / 'snap.json')
    res = file_snap_save(path, {'a': '1', 'n': 2015101325})
    assert res['ok'] is True and res['count'] == 2 and res['error'] == ''
    assert ISO.match(res['saved_at'])
    assert _raw(path)['table'] == {'a': '1', 'n': '2015101325'}


def test_file_snap_save_twice_keeps_previous_as_bak(tmp_path):
    """Второй снимок не съедает первый: прежняя копия рядом с .bak."""
    path = tmp_path / 'snap.json'
    file_snap_save(str(path), {'a': 'old'})
    file_snap_save(str(path), {'a': 'new'})
    assert _raw(path)['table'] == {'a': 'new'}
    assert _raw(str(path) + '.bak')['table'] == {'a': 'old'}


def test_file_snap_load_missing_is_first_visit(tmp_path):
    """Нет файла — table None и пустая ошибка: первый заход не поломка."""
    assert file_snap_load(str(tmp_path / 'none.json')) == \
        {'table': None, 'saved_at': '', 'error': ''}


def test_file_snap_load_broken_json_reports_error(tmp_path):
    """Порченый JSON назван, а не проглочен: table None, ошибка непустая."""
    path = tmp_path / 'snap.json'
    path.write_text('{ не json', encoding='utf-8')
    got = file_snap_load(str(path))
    assert got['table'] is None and got['error'].startswith('JSONDecodeError')


def test_file_snap_load_directory_reports_error(tmp_path):
    """Каталог на месте снимка — IsADirectoryError словами, а не исключение."""
    got = file_snap_load(str(tmp_path))
    assert got['table'] is None and got['error'].startswith('IsADirectoryError')


def test_file_snap_save_error_keeps_contract_and_no_temp(tmp_path, monkeypatch):
    """OSError при записи — штатный ответ {'ok': False}, мусорных .tmp не остается."""
    def boom(*a, **kw):
        raise OSError('диск кончился')
    monkeypatch.setattr(mod.json, 'dump', boom)
    path = tmp_path / 'snap.json'
    res = file_snap_save(str(path), {'a': '1'})
    assert res['ok'] is False and res['error'].startswith('OSError')
    assert not path.exists() and list(tmp_path.glob('*.tmp')) == []


@pytest.mark.xfail(strict=True, reason='BUG: в file_snap_save ветка except читает tmp '
                                       'до mkstemp — OSError от makedirs (каталог-блокировщик) '
                                       'превращается в NameError вместо ответа {"ok": False}')
def test_file_snap_save_unusable_folder_returns_error_not_crash(tmp_path):
    """Обычный файл на месте каталога: обещан ok False со внятной ошибкой."""
    blocker = tmp_path / 'blocker'
    blocker.write_text('не папка', encoding='utf-8')
    res = file_snap_save(str(blocker / 'snap.json'), {'a': '1'})
    assert res['ok'] is False and res['error']


# ————— diff —————

def test_file_snap_diff_first_saves_and_calls_it_first(tmp_path):
    """Первый заход: first True, пустой дифф, снимок положен."""
    path = str(tmp_path / 'snap.json')
    res = file_snap_diff(path, {'a': '1'})
    assert res['ok'] is True and res['first'] is True and res['error'] == ''
    assert res['changed'] == {} and res['added'] == {} and res['same'] == 0
    assert ISO.match(res['saved_at'])
    assert _raw(path)['table'] == {'a': '1'}


def test_file_snap_diff_without_save_writes_nothing(tmp_path):
    """save=False на первом заходе — только сверка: файла создано не было."""
    path = tmp_path / 'snap.json'
    res = file_snap_diff(str(path), {'a': '1'}, save=False)
    assert res['first'] is True and res['saved_at'] == ''
    assert not path.exists()


def test_file_snap_diff_reports_changes_added_removed_same(tmp_path):
    """Полный круг: сдвинутые, новые, пропавшие и такие же — по ключам обеих таблиц."""
    path = str(tmp_path / 'snap.json')
    first = file_snap_save(path, {'a': '1', 'b': '2', 'c': '3'})
    res = file_snap_diff(path, {'a': '1', 'b': '9', 'd': '4'})
    assert res['first'] is False
    assert res['changed'] == {'b': {'was': '2', 'now': '9'}}
    assert res['added'] == {'d': '4'} and res['removed'] == {'c': '3'}
    assert res['same'] == 1 and res['prev_saved_at'] == first['saved_at']
    assert _raw(path)['table'] == {'a': '1', 'b': '9', 'd': '4'}


def test_file_snap_diff_dry_run_keeps_old_snapshot(tmp_path):
    """save=False дифф не двигает память: прежние значения остались на месте."""
    path = tmp_path / 'snap.json'
    first = file_snap_save(str(path), {'a': '1'})
    res = file_snap_diff(str(path), {'a': '2'}, save=False)
    assert res['changed'] == {'a': {'was': '1', 'now': '2'}} and res['saved_at'] == ''
    assert file_snap_load(str(path))['table'] == {'a': '1'}
    assert file_snap_load(str(path))['saved_at'] == first['saved_at']


def test_file_snap_diff_stringifies_numbers_without_false_change(tmp_path):
    """Ключ про «2015101325»: int при новой считке — то же значение, не изменение."""
    path = str(tmp_path / 'snap.json')
    file_snap_save(path, {'ep': 2015101325})
    res = file_snap_diff(path, {'ep': 2015101325})
    assert res['changed'] == {} and res['same'] == 1


# ————— CLI —————

def test_file_snap_cli_show_prints_table(tmp_path):
    """Дым CLI: `show` печатает строки таблицы и saved_at, выходит нулем."""
    path = tmp_path / 'snap.json'
    file_snap_save(str(path), {'ariete': '2015101325'})
    proc = subprocess.run([sys.executable, '-m', 'file_.file_snap', 'show', str(path)],
                          cwd=REPO, env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert 'ariete' in proc.stdout and '2015101325' in proc.stdout
    assert proc.stdout.rstrip().endswith('err=')
