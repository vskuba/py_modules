"""Тесты «Ready»: сессия отработала без человека — флаг горит, взглянули — снят.

Файл состояния — во временном каталоге; tmux и процессы не зовутся, экран задаётся
множеством `shown` напрямую, как его передаёт сборка таблицы.
"""
import json
import os
from pathlib import Path

import pytest

import claude_.session.claude_session_ready as ready


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Состояние «Ready» — в файле временного каталога, а не в `~/.cache`."""
    monkeypatch.setattr(ready, 'CLAUDE_SESSION_READY_FILE', str(tmp_path / 'ready.json'))
    return tmp_path


def test_worked_then_idle_without_look_is_ready():
    """Сессия была «работает», стала «ждёт», человек не подходил — результат ждёт его."""
    ready.claude_session_ready_mark([_row(status='busy')], set())
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is True


def test_never_worked_session_is_not_ready():
    """Сессия, которая ничего не делала, — обычная «ждёт», а не «Ready»."""
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is False


@pytest.mark.parametrize('status', ['busy', 'shell', 'waiting'])
def test_still_working_session_is_never_ready(status):
    ready.claude_session_ready_mark([_row(status=status)], set())
    rows = [_row(status=status)]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is False


def test_pane_on_screen_counts_as_a_look():
    """Панель сессии видна на активном окне — человек уже видит результат, флага нет."""
    ready.claude_session_ready_mark([_row(status='busy', pane='main:0.1')], set())
    rows = [_row(status='idle', pane='main:0.1')]
    ready.claude_session_ready_mark(rows, {'main:0.1'})
    assert rows[0]['ready'] is False


def test_pane_of_another_session_is_not_a_look():
    ready.claude_session_ready_mark([_row(status='busy')], set())
    rows = [_row(status='idle', pane='main:0.1')]
    ready.claude_session_ready_mark(rows, {'main:0.2'})
    assert rows[0]['ready'] is True


def test_click_clears_ready_and_new_work_brings_it_back():
    ready.claude_session_ready_mark([_row(status='busy')], set())
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is True

    ready.claude_session_ready_seen(session_id='sess-1')
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is False

    ready.claude_session_ready_mark([_row(status='busy')], set())      # снова взялась за работу
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is True


def test_click_by_process_key_clears_after_resume():
    """После `/resume` `sessionId` новый — взгляд по прежнему процессу тоже снимает флаг."""
    ready.claude_session_ready_mark([_row(status='busy')], set())
    ready.claude_session_ready_seen(session_id='', pid=4321)
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is False


def test_resume_under_new_id_keeps_the_work_mark():
    """Сессия после `/resume` — другой `sessionId`, тот же процесс: работа узнаётся по ключу `pid:`."""
    ready.claude_session_ready_mark([_row(status='busy', sessionId='sess-old')], set())
    rows = [_row(status='idle', sessionId='sess-new')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is True


def test_background_job_key_carries_the_mark_to_its_window():
    """Окно в фоновую сессию — другой `sessionId`, тот же `job`: флаг приходит туда же."""
    ready.claude_session_ready_mark([_row(status='busy', sessionId='job-1', pid=0, job='job-1')], set())
    rows = [_row(status='idle', sessionId='sess-window', pid=0, job='job-1')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is True


def test_marks_of_several_sessions_do_not_leak():
    ready.claude_session_ready_mark([_row(sessionId='sess-1', pid=1, status='busy')], set())
    rows = [_row(sessionId='sess-2', pid=2, status='idle'), _row(sessionId='sess-1', pid=1, status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert [row['ready'] for row in rows] == [False, True]


def test_state_survives_between_table_builds():
    """Сборка таблицы зовётся раз в пару секунд — отметки живут в файле между сборками."""
    ready.claude_session_ready_mark([_row(status='busy')], set())
    state = json.loads(_path().read_text(encoding='utf-8'))
    assert state['sess-1']['worked'] > 0 and 'seen' not in state['sess-1']


def test_broken_file_is_treated_as_empty():
    _path().write_text('{"sess-1": битый', encoding='utf-8')
    rows = [_row(status='idle')]
    ready.claude_session_ready_mark(rows, set())
    assert rows[0]['ready'] is False
    assert isinstance(json.loads(_path().read_text(encoding='utf-8')), dict)


def _row(**over) -> dict:
    """Строка таблицы сессий — только поля, которые читает «Ready»."""
    row = {'sessionId': 'sess-1', 'pid': 4321, 'status': 'idle', 'pane': '', 'job': ''}
    row.update(over)
    return row


def _path() -> Path:
    return Path(os.path.expanduser(ready.CLAUDE_SESSION_READY_FILE))
