"""Тесты подъёма сессий после обрыва: снимок вкладок, окно «была открыта», подъём и возврат вкладок.

tmux, IDE, живые цели и список сессий подменены; файлы снимка и отметки — во временном
каталоге; время стоит. Проверяются решения (кого считать открытым на момент обрыва, кого
поднимать, куда вешать вкладку) и собираемая команда, а не работа tmux.
"""
import json
import os
import time
from pathlib import Path

import pytest

import claude_.session.claude_session_restore as restore

# Часы теста: стоят на месте, но в пределах реального «сейчас» — отметки файлов tmux-запуска
# сравниваются с ними без поправки на то, сколько тест уже идёт.
NOW = time.time()


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Файлы — в временном каталоге, окружение (tmux, IDE, цели, названия) — заглушки."""
    monkeypatch.setattr(restore, 'CLAUDE_SESSION_RESTORE_FILE', str(tmp_path / 'snapshot.json'))
    monkeypatch.setattr(restore, 'CLAUDE_SESSION_RESTORE_STAMP', str(tmp_path / 'restore.stamp'))
    monkeypatch.setattr(restore, 'time', _Clock())
    monkeypatch.setattr(restore, 'claude_session_live_list', lambda: [])
    monkeypatch.setattr(restore, 'claude_session_goal_get', lambda *keys: {})
    monkeypatch.setattr(restore, 'claude_session_name_get', lambda *keys: '')
    monkeypatch.setattr(restore, 'jetbrains_tab_attach', lambda cwd, session, strict_only=False: '')
    monkeypatch.setattr(restore, 'tmux_clients', lambda: [])
    monkeypatch.setattr(restore, 'tmux_session_new', lambda name, cwd, command: pytest.fail('tmux звать нельзя'))
    return tmp_path


# ————— снимок открытых вкладок —————

def test_only_visible_human_sessions_are_snapshotted():
    """Скрытые копии, фоновые и вложенные запуски во вкладки не возвращают — в снимок не идут."""
    restore.claude_session_restore_snapshot([
        _row(sessionId='sess-tab', pane='main:0.1'),
        _row(sessionId='sess-hidden', pane='main:0.2', visible=False),
        _row(sessionId='sess-bg', pane='main:0.3', kind='bg'),
        _row(sessionId='sess-no-place', pane='', visible=False),
        _row(sessionId='', pane='main:0.4'),
    ])
    assert set(_snapshot()) == {'sess-tab'}


def test_snapshot_remembers_where_the_session_lived():
    restore.claude_session_restore_snapshot([_row(sessionId='sess-a', cwd='/w/cai/', host='PyCharm',
                                                  pane='main:0.1', title='Разбор отчёта')])
    item = _snapshot()['sess-a']
    assert item['cwd'] == '/w/cai/' and item['project'] == 'cai'
    assert item['title'] == 'Разбор отчёта' and item['host'] == 'PyCharm' and item['seen'] == NOW


def test_visible_without_pane_but_with_ide_host_is_snapshotted():
    """Вкладка IDE вне tmux: панели нет, но `host` есть — сессию есть чему возвращать."""
    restore.claude_session_restore_snapshot([_row(sessionId='sess-ide', pane='', host='PhpStorm')])
    assert _snapshot()['sess-ide']['host'] == 'PhpStorm'


def test_snapshot_refreshes_seen_and_keeps_the_rest():
    _write_snapshot({'sess-old': {'cwd': '/w/a', 'title': 'Старая', 'project': 'a', 'host': '', 'seen': NOW - 60},
                     'sess-live': {'cwd': '/w/b', 'title': 'Живая', 'project': 'b', 'host': '', 'seen': NOW - 60}})
    restore.claude_session_restore_snapshot([_row(sessionId='sess-live', pane='main:0.1')])
    snapshot = _snapshot()
    assert set(snapshot) == {'sess-old', 'sess-live'}
    assert snapshot['sess-live']['seen'] == NOW and snapshot['sess-old']['seen'] == NOW - 60


def test_never_opened_for_a_week_drops_out_of_snapshot():
    """Просроченная отметка — сессия уже не «на момент обрыва»: из снимка долой."""
    _write_snapshot({'sess-dead': {'cwd': '/w/a', 'title': '', 'project': 'a', 'host': '',
                                   'seen': NOW - restore.CLAUDE_SESSION_RESTORE_KEEP - 1}})
    restore.claude_session_restore_snapshot([_row(sessionId='sess-live', pane='main:0.1')])
    assert set(_snapshot()) == {'sess-live'}


def test_snapshot_of_broken_file_starts_clean_and_still_saves():
    _write_snapshot('это не json')
    restore.claude_session_restore_snapshot([_row(sessionId='sess-a', pane='main:0.1')])
    assert set(_snapshot()) == {'sess-a'}


# ————— окно «была открыта на момент обрыва» —————

def test_pending_skips_sessions_alive_now():
    _write_snapshot(_entries(['sess-alive', 'sess-dead']))
    pending = restore.claude_session_restore_pending([_row(sessionId='sess-alive', pane='main:0.1')])
    assert [item['sessionId'] for item in pending] == ['sess-dead']


def test_pending_needs_a_folder_that_exists(tmp_path):
    """Поднимать то, чего на диске нет, нельзя: удалённую папку пропускаем."""
    snapshot = _entries(['sess-here'])
    snapshot['sess-gone'] = {'cwd': str(tmp_path / 'deleted'), 'title': 'gone', 'project': 'gone',
                             'host': '', 'seen': NOW}
    _write_snapshot(snapshot)
    assert [item['sessionId'] for item in restore.claude_session_restore_pending([])] == ['sess-here']


def test_pending_skips_session_alive_in_a_hidden_window():
    """Живую сессию, которую просто не показывают, повторно не поднимают — её вкладку возвращает `attach`."""
    _write_snapshot(_entries(['sess-up']))

    assert restore.claude_session_restore_pending(
        [_row(sessionId='sess-up', pane='cc-restore-1:0.1', visible=False, hidden=True)]) == []


def test_pending_sorted_by_project_then_title():
    _write_snapshot(_entries(['sess-be', 'sess-ae']))
    assert [item['sessionId'] for item in restore.claude_session_restore_pending([])] == ['sess-ae', 'sess-be']


def test_session_closed_long_before_crash_is_not_raised():
    """Закрытая руками (✖) сессия выпадает: её отметка стареет дальше окна."""
    snapshot = _entries(['sess-late'])
    snapshot['sess-closed'] = {'cwd': str(_mkproj('closed')), 'title': 'closed', 'project': 'closed',
                               'host': '', 'seen': NOW - restore.CLAUDE_SESSION_RESTORE_WINDOW - 60}
    _write_snapshot(snapshot)
    assert [item['sessionId'] for item in restore.claude_session_restore_pending([])] == ['sess-late']


def test_tab_opened_after_start_does_not_shift_the_window():
    """Вкладка, открытая уже после старта IDE, свежее всех — от неё окно отсчитывать нельзя,
    иначе старый набор выпал бы. Окно считается от самой свежей отметки среди УШЕДШИХ."""
    snapshot = _entries(['sess-old'], offset_of=lambda sid: restore.CLAUDE_SESSION_RESTORE_WINDOW - 10)
    snapshot['sess-new'] = {'cwd': str(_mkproj('new')), 'title': 'new', 'project': 'new',
                            'host': '', 'seen': NOW + 3600}
    _write_snapshot(snapshot)
    rows = [_row(sessionId='sess-new', pane='main:0.1')]

    assert [item['sessionId'] for item in restore.claude_session_restore_pending(rows)] == ['sess-old']


def test_snapshot_with_only_visible_sessions_raises_nothing():
    """Все отмеченные сессии живы и на виду — «на момент обрыва» никого нет."""
    _write_snapshot(_entries(['sess-a']))
    assert restore.claude_session_restore_pending([_row(sessionId='sess-a')]) == []


# ————— подъём —————

def test_run_restores_each_pending_session_in_its_own_tmux(tmp_path, monkeypatch):
    """Первый запуск после обрыва: каждой сессии — своя сессия tmux в своей папке."""
    calls = _tmux(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    restored = restore.claude_session_restore_run()

    assert calls[0][0] == 'cc-restore-1' and calls[0][1] == str(_mkproj('a'))
    assert restored == [{'sessionId': 'sess-a', 'project': 'a', 'title': 'a',
                         'host': '', 'cwd': str(_mkproj('a')), 'tmux': 'cc-restore-1', 'tab': ''}]


def test_run_resume_command_quotes_id_and_goes_after_double_dash(monkeypatch):
    """Флаги самого claude — после `--`: claude-shell разбирает свои и `--resume` не знает."""
    calls = _tmux(monkeypatch)
    _write_snapshot({'sess/odd id': {'cwd': str(_mkproj('a')), 'title': 'a', 'project': 'a',
                                     'host': '', 'seen': NOW}})

    restore.claude_session_restore_run()

    assert calls[0][2][:2] == ['bash', '-ic']
    shell = calls[0][2][2]
    assert shell.startswith('exec claude-shell -- --resume ') and "'sess/odd id'" in shell


def test_run_numbering_follows_the_sorted_order(monkeypatch):
    calls = _tmux(monkeypatch)
    _write_snapshot(_entries(['sess-b', 'sess-a']))

    assert [item['tmux'] for item in restore.claude_session_restore_run()] == ['cc-restore-1', 'cc-restore-2']
    assert calls[0][1] == str(_mkproj('a'))


def test_run_wakes_running_goals_but_not_paused_ones(monkeypatch):
    """Цель человека на паузе (`g =`) не будится сама; идущая — получает `g +` первым сообщением."""
    calls = _tmux(monkeypatch)
    monkeypatch.setattr(restore, 'claude_session_goal_get',
                        lambda *keys: {'held_at': NOW - 10} if keys and 'held' in str(keys[0]) else {'goal': 'доделать'})
    _write_snapshot(_entries(['sess-held', 'sess-run']))

    restore.claude_session_restore_run()

    commands = {cwd: command[2] for _name, cwd, command in calls}
    assert "'g +'" in commands[str(_mkproj('run'))] and "'g +'" not in commands[str(_mkproj('held'))]


def test_run_prefers_the_named_title_over_the_snapshot_one(monkeypatch):
    _tmux(monkeypatch)
    monkeypatch.setattr(restore, 'claude_session_name_get', lambda *keys: 'Своё название')
    _write_snapshot(_entries(['sess-a'], title_of=lambda sid: 'Заголовок Claude'))

    assert restore.claude_session_restore_run()[0]['title'] == 'Своё название'


def test_run_uses_the_ide_of_the_project_only_when_it_is_open(monkeypatch):
    _tmux(monkeypatch)
    monkeypatch.setattr(restore, 'jetbrains_tab_attach', lambda cwd, session, strict_only=False: 'PyCharm')
    _write_snapshot(_entries(['sess-a']))

    restored = restore.claude_session_restore_run()

    assert restored[0]['tab'] == 'PyCharm'


def test_run_skips_session_whose_tmux_refused_to_start(monkeypatch):
    monkeypatch.setattr(restore, 'tmux_session_new', lambda name, cwd, command: False)
    _write_snapshot(_entries(['sess-a']))
    assert restore.claude_session_restore_run() == []


def test_run_does_nothing_when_other_sessions_are_alive(monkeypatch):
    """Не первый запуск — подъёма нет, только возврат вкладок живым."""
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-x', pane='main:0.1'), _row(sessionId='sess-y', pane='main:0.2')])
    calls = _tmux(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_run() == [] and calls == []


def test_run_happens_once_per_crash(monkeypatch):
    """Второй терминал, открытый следом, не поднимает те же сессии снова: держим отметку."""
    calls = _tmux(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    assert len(restore.claude_session_restore_run()) == 1
    assert restore.claude_session_restore_run() == [] and len(calls) == 1


def test_run_of_empty_snapshot_raises_nothing(monkeypatch):
    calls = _tmux(monkeypatch)
    assert restore.claude_session_restore_run() == [] and calls == []


def test_force_raises_sessions_past_the_cooldown(monkeypatch):
    monkeypatch.setattr(restore, 'tmux_session_new', lambda name, cwd, command: True)
    monkeypatch.setattr(restore, 'claude_session_live_list', lambda: [_row(sessionId='sess-x')])
    _write_snapshot(_entries(['sess-a']))
    restore._claude_session_restore_stamp()

    assert len(restore.claude_session_restore_run(force=True)) == 1


# ————— возврат вкладок живым —————

def test_attach_opens_tab_for_hidden_session_of_the_crash_set(monkeypatch):
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-a', cwd=str(_mkproj('a')), pane='cc-restore-1:0.1',
                                      visible=False, hidden=True)])
    tabs = []
    monkeypatch.setattr(restore, 'jetbrains_tab_attach',
                        lambda cwd, session, strict_only=False: tabs.append((cwd, session, strict_only)) or 'PyCharm')
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_attach() == [{'tmux': 'cc-restore-1', 'project': 'a', 'tab': 'PyCharm'}]
    assert tabs == [(str(_mkproj('a')), 'cc-restore-1', True)]      # своя IDE, а не первая живая


def test_attach_skips_session_another_terminal_already_shows(monkeypatch):
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-a', pane='cc-restore-1:0.1', visible=False, hidden=True)])
    monkeypatch.setattr(restore, 'tmux_clients', lambda: [{'session': 'cc-restore-1'}])
    calls = _tabs(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_attach() == [] and calls == []


def test_attach_opens_one_tab_per_tmux_session(monkeypatch):
    """Вкладка — на сессию tmux целиком: несколько окон-сессий в ней показывает одна вкладка."""
    monkeypatch.setattr(restore, 'claude_session_live_list', lambda: [
        _row(sessionId='sess-a', pane='cc-restore-1:0.1', visible=False, hidden=True),
        _row(sessionId='sess-b', pane='cc-restore-1:0.2', visible=False, hidden=True)])
    calls = []
    monkeypatch.setattr(restore, 'jetbrains_tab_attach',
                        lambda cwd, session, strict_only=False: calls.append(session) or 'PyCharm')
    _write_snapshot(_entries(['sess-a', 'sess-b']))

    assert restore.claude_session_restore_attach() == [{'tmux': 'cc-restore-1', 'project': 'cai', 'tab': 'PyCharm'}]
    assert calls == ['cc-restore-1']


def test_attach_leaves_session_without_ide_project_for_next_start(monkeypatch):
    """IDE с этим проектом ещё не открыта (`strict_only`) — сессия ждёт следующего старта."""
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-a', pane='cc-restore-1:0.1', visible=False, hidden=True)])
    calls = []
    monkeypatch.setattr(restore, 'jetbrains_tab_attach',
                        lambda cwd, session, strict_only=False: calls.append((session, strict_only)) or '')
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_attach() == [] and calls == [('cc-restore-1', True)]


def test_attach_ignores_sessions_outside_the_crash_set(monkeypatch):
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-new', pane='cc-x:0.1', visible=False, hidden=True)])
    calls = _tabs(monkeypatch)
    _write_snapshot(_entries(['sess-old']))

    assert restore.claude_session_restore_attach() == [] and calls == []


def test_attach_does_not_touch_session_already_on_screen(monkeypatch):
    """Сессию с вкладки — ту, что и так на экране, — в набор «на момент обрыва» не берут."""
    monkeypatch.setattr(restore, 'claude_session_live_list', lambda: [
        _row(sessionId='sess-shown', pane='main:0.1'),
        _row(sessionId='sess-hidden', pane='cc-restore-1:0.1', visible=False, hidden=True)])
    calls = []
    monkeypatch.setattr(restore, 'jetbrains_tab_attach',
                        lambda cwd, session, strict_only=False: calls.append(session) or 'PyCharm')
    _write_snapshot(_entries(['sess-shown', 'sess-hidden']))

    assert [item['tmux'] for item in restore.claude_session_restore_attach()] == ['cc-restore-1']
    assert calls == ['cc-restore-1']


def test_attach_ignores_nested_launch_of_a_snapshotted_session(monkeypatch):
    """Запуск внутри другой сессии (`nested`) — не спрятанная копия: своей вкладки он не просит."""
    monkeypatch.setattr(restore, 'claude_session_live_list',
                        lambda: [_row(sessionId='sess-a', pane='main:0.0', visible=False, hidden=False)])
    calls = _tabs(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_attach() == [] and calls == []


def test_attach_ignores_session_that_lives_without_tmux(monkeypatch):
    monkeypatch.setattr(restore, 'claude_session_live_list', lambda: [_row(sessionId='sess-a', pane='')])
    calls = _tabs(monkeypatch)
    _write_snapshot(_entries(['sess-a']))

    assert restore.claude_session_restore_attach() == [] and calls == []


# ————— вспомогательное —————

class _Clock:
    # Время теста стоит: окна и отметки сравниваются без погрешности на скорость прогона.

    def time(self):
        return NOW


def _row(**over) -> dict:
    row = {'sessionId': 'sess-a', 'cwd': '/w/cai', 'title': '', 'pane': '', 'host': '',
           'kind': '', 'visible': True, 'hidden': False}
    row.update(over)
    return row


def _mkproj(short: str) -> Path:
    """Папка проекта во временном каталоге: `pending` требует, чтобы она существовала."""
    path = _root() / 'projects' / short
    path.mkdir(parents=True, exist_ok=True)
    return path


def _entries(session_ids, offset_of=lambda sid: 0, title_of=lambda sid: sid.replace('sess-', '')) -> dict:
    """Снимок по списку id: у каждой сессии — своя существующая папка, отметка свежая."""
    return {sid: {'cwd': str(_mkproj(sid.replace('sess-', ''))), 'title': title_of(sid),
                  'project': sid.replace('sess-', ''), 'host': '', 'seen': NOW - offset_of(sid)}
            for sid in session_ids}


def _tabs(monkeypatch) -> list:
    """Заглушка IDE: вкладка открывается, вызовы (сессия tmux, `strict_only`) записываются."""
    calls = []

    def attach(cwd, session, strict_only=False):
        calls.append((session, strict_only))
        return 'PyCharm'

    monkeypatch.setattr(restore, 'jetbrains_tab_attach', attach)
    return calls


def _tmux(monkeypatch) -> list:
    """Заглушка tmux: поднять сессию можно, вызовы записываются."""
    calls = []
    monkeypatch.setattr(restore, 'tmux_session_new',
                        lambda name, cwd, command: calls.append((name, cwd, command)) or True)
    return calls


def _write_snapshot(value) -> None:
    _path().write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def _snapshot():
    return restore._claude_session_restore_read()


def _root() -> Path:
    return _path().parent


def _path() -> Path:
    return Path(os.path.expanduser(restore.CLAUDE_SESSION_RESTORE_FILE))
