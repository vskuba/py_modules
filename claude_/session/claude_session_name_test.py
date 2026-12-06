"""Тесты своего названия сессии: запись по обоим ключам, чтение по первому найденному, битый файл.

Файл названий — во временном каталоге, живых процессов и `~/.cache` тест не трогает.
"""
import json
import os
import time
from pathlib import Path

import pytest

import claude_.session.claude_session_name as name


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Названия — в файле временного каталога, а не в `~/.cache` человека."""
    path = tmp_path / 'names.json'
    monkeypatch.setattr(name, 'CLAUDE_SESSION_NAME_FILE', str(path))
    return path


def test_name_is_stored_under_both_session_and_process_keys():
    """Одного `sessionId` мало: после `/resume` разговор новый, а процесс прежний."""
    name.claude_session_name_set('Ссылки в статусной строке', 'sess-old', pid=4321)
    data = _read()
    assert data['sess-old']['name'] == 'Ссылки в статусной строке'
    assert data['pid:4321']['name'] == 'Ссылки в статусной строке'
    assert data['pid:4321']['at'] == pytest.approx(time.time(), abs=5)


def test_name_found_by_process_key_after_resume_changes_session_id():
    name.claude_session_name_set('Ревизия ссылок', 'sess-old', pid=4321)
    assert name.claude_session_name_get('sess-new', 'pid:4321') == 'Ревизия ссылок'


def test_first_known_key_wins_and_unknown_gives_empty():
    _write({'sess-1': {'name': 'Прежнее', 'at': 1}, 'pid:7': {'name': 'Новое', 'at': 2}})
    assert name.claude_session_name_get('sess-1', 'pid:7') == 'Прежнее'
    assert name.claude_session_name_get('', 'pid:7') == 'Новое'
    assert name.claude_session_name_get('нет-такого', 'pid:99') == ''


def test_found_key_does_not_fall_through_to_the_next_one():
    """Ключ найден — дальше не ищем: запись с пустым названием не уступает место другой под тем же процессом."""
    _write({'sess-1': {'name': '', 'at': 2}, 'pid:7': {'name': 'Старое', 'at': 1}})
    assert name.claude_session_name_get('sess-1', 'pid:7') == ''


def test_name_set_by_process_only_keeps_the_process_key():
    """Хук знает только процесс: `sessionId` пустой — в файл попадает один ключ `pid:`."""
    name.claude_session_name_set('Только процесс', pid=9)
    assert set(_read()) == {'pid:9'}
    assert name.claude_session_name_get('любой-ид', 'pid:9') == 'Только процесс'


def test_without_any_key_nothing_is_remembered():
    name.claude_session_name_set('Ни ключа')
    assert _read() == {}
    assert name.claude_session_name_get('sess-1', 'pid:1') == ''


def test_renaming_replaces_the_previous_one():
    name.claude_session_name_set('Первое название', 'sess-1', pid=5)
    name.claude_session_name_set('Второе название', 'sess-1', pid=5)
    assert name.claude_session_name_get('sess-1') == 'Второе название'
    assert name.claude_session_name_get('pid:5') == 'Второе название'


def test_other_sessions_names_survive_next_write():
    """Запись — перечитывание всего файла: название другой сессии не должно пропасть."""
    name.claude_session_name_set('Первая', 'sess-1')
    name.claude_session_name_set('Вторая', 'sess-2')
    assert name.claude_session_name_get('sess-1') == 'Первая'
    assert name.claude_session_name_get('sess-2') == 'Вторая'


def test_empty_name_reads_empty_though_record_exists():
    _write({'sess-1': {'name': '', 'at': 1}})
    assert name.claude_session_name_get('sess-1') == ''


@pytest.mark.parametrize('body', ['', 'не json', '[]', 'null', '42'])
def test_broken_file_reads_empty_and_write_repairs_it(body):
    """Файл битый или его нет — это «названий нет», а не падение статусной строки."""
    sandbox = _as_file(body)
    assert name.claude_session_name_get('sess-1', 'pid:3') == ''
    name.claude_session_name_set('Чиним', 'sess-1')
    assert name.claude_session_name_get('sess-1') == 'Чиним'
    assert _read() and _read()['sess-1']['name'] == 'Чиним'
    assert list(sandbox.parent.glob('*.tmp')) == []


def test_write_leaves_no_temp_file_behind():
    """Запись атомарная: через временный файл и `os.replace` — мусора на диске не остаётся."""
    name.claude_session_name_set('Чисто', 'sess-1', pid=2)
    assert [item.name for item in _path().parent.iterdir()] == ['names.json']


def _read() -> dict:
    try:
        with open(_path(), encoding='utf-8') as handle:
            return json.load(handle)
    except OSError:
        return {}


def _write(value) -> None:
    with open(_path(), 'w', encoding='utf-8') as handle:
        json.dump(value, handle)


def _as_file(body: str):
    """Файл названий с произвольным содержимым — для проверки битого файла."""
    path = _path()
    path.write_text(body, encoding='utf-8')
    return path


def _path() -> Path:
    return Path(os.path.expanduser(name.CLAUDE_SESSION_NAME_FILE))
