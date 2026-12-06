"""Тесты `claude_session_close`: закрытие сессии из таблицы — в два клика, своим сигналом.

Состояние взвода — во временном файле вместо `~/.cache/claude-session-close.json`; живые
сессии, `tmux` и `os.kill` — двойники. Проверяется своя логика модуля: окно второго клика,
свой ключ у скрытой строки, закрытие всех скрытых копий беседы и причина отказа.
"""
import json
import signal
import time

import pytest

import claude_.session.claude_session_close as close


@pytest.fixture(autouse=True)
def calls(tmp_path, monkeypatch):
    """Файл взвода — во временном каталоге; сигналы и `tmux` собираются в список вызовов."""
    armed = tmp_path / 'claude-session-close.json'
    monkeypatch.setattr(close, 'CLAUDE_SESSION_CLOSE_ARMED', str(armed))
    calls = {'kill': [], 'pane': [], 'armed': armed}
    monkeypatch.setattr(close.os, 'kill', lambda pid, sig: calls['kill'].append((pid, sig)))
    monkeypatch.setattr(close, 'tmux_pane_kill', lambda pane: calls['pane'].append(pane) or True)
    monkeypatch.setattr(close, 'claude_session_live_find', lambda session_id: {})
    monkeypatch.setattr(close, 'claude_session_live_list', lambda: [])
    return calls


def _find(monkeypatch, row):
    """Живая сессия, которую находит поиск, — строка таблицы `claude_session_live_list`."""
    monkeypatch.setattr(close, 'claude_session_live_find', lambda session_id: dict(row or {}))


def _list(monkeypatch, rows):
    """Таблица целиком — по ней клик по скрытой строке собирает все скрытые копии беседы."""
    monkeypatch.setattr(close, 'claude_session_live_list', lambda: [dict(row) for row in rows])


def _row(session_id='sess-a', pid=4242, pane='dev:0.1', **fields):
    row = {'sessionId': session_id, 'pid': pid, 'pane': pane, 'hidden': False, 'job': ''}
    row.update(fields)
    return row


def _write_armed(path, armed):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(armed), encoding='utf-8')


# ————— два клика —————

def test_first_click_arms_and_second_closes_panel(monkeypatch, calls):
    """Первый клик только взводит, второй в том же окне — закрывает панель tmux."""
    _find(monkeypatch, _row())
    assert close.claude_session_close_click('sess-a') == 'armed'
    assert calls['pane'] == [], 'пока только взведение'
    assert json.loads(calls['armed'].read_text(encoding='utf-8'))['sess-a']
    assert close.claude_session_close_click('sess-a') == 'closed'
    assert calls['pane'] == ['dev:0.1']


def test_second_click_after_window_arms_again_instead_of_closing(monkeypatch, calls):
    """Второй клик позже окна — это новый первый: крестик гаснет сам, закрывать рано."""
    _find(monkeypatch, _row())
    assert close.claude_session_close_click('sess-a') == 'armed'
    _write_armed(calls['armed'], {'sess-a': time.time() - close.CLAUDE_SESSION_CLOSE_WINDOW - 1})
    assert close.claude_session_close_click('sess-a') == 'armed'
    assert calls['pane'] == []


def test_second_click_disarms_before_closing(monkeypatch, calls):
    """Взвод снимается до закрытия: отказ не оставил крестик красным насовсем."""
    _find(monkeypatch, _row())
    close.claude_session_close_click('sess-a')
    monkeypatch.setattr(close, 'tmux_pane_kill', lambda pane: False)
    assert close.claude_session_close_click('sess-a').startswith('tmux не закрыл')
    assert close.claude_session_close_armed() == {}


def test_unknown_session_is_not_armed(monkeypatch, calls):
    """Сессии нет среди живых — отказ, и файл взвода не трогается."""
    _find(monkeypatch, None)
    assert close.claude_session_close_click('sess-gone') == 'сессии sess-gone нет среди живых'
    assert not calls['armed'].exists()


def test_corrupt_arm_file_counts_as_disarmed(monkeypatch, calls):
    """Файл взвода битый — считаем, что ничего не взведено, а не падаем на первом клике."""
    _find(monkeypatch, _row())
    calls['armed'].write_text('{не json', encoding='utf-8')
    assert close.claude_session_close_click('sess-a') == 'armed'


def test_arm_leaves_no_temp_file_behind(monkeypatch, calls, tmp_path):
    """Запись взвода атомарна: после клика в каталоге только сам файл, без `.tmp`-хвостов."""
    _find(monkeypatch, _row())
    close.claude_session_close_click('sess-a')
    assert [path.name for path in tmp_path.iterdir()] == ['claude-session-close.json']


def test_armed_reports_only_entries_within_window(calls):
    """Список взведённых — свежие: погасшие выпадают сами, без правой записи."""
    window = close.CLAUDE_SESSION_CLOSE_WINDOW
    _write_armed(calls['armed'], {'live': time.time() - window + 1, 'dead': time.time() - window - 1})
    assert list(close.claude_session_close_armed()) == ['live']


# ————— сессия без панели —————

def test_session_without_pane_stops_by_signal(monkeypatch, calls):
    """Сессия во вкладке IDE: панели нет — процесс `claude` получает SIGTERM, вкладка остаётся."""
    _find(monkeypatch, _row(pane=''))
    assert close.claude_session_close_click('sess-a') == 'armed'
    assert close.claude_session_close_click('sess-a') == 'closed'
    assert calls['kill'] == [(4242, signal.SIGTERM)]
    assert calls['pane'] == []


def test_session_that_refused_signal_reports_reason(monkeypatch, calls):
    """Процесс уже лёг — не «закрыто», а причина: иначе крестик обещал то, чего не сделал."""
    def dead(pid, sig):
        raise ProcessLookupError(3, 'No such process')

    _find(monkeypatch, _row(pane=''))
    close.claude_session_close_click('sess-a')
    monkeypatch.setattr(close.os, 'kill', dead)
    assert close.claude_session_close_click('sess-a') == 'процесс 4242 не остановлен: [Errno 3] No such process'


# ————— скрытая строка —————

def test_hidden_click_closes_every_hidden_copy(monkeypatch, calls):
    """Крестик скрытой строки закрывает все скрытые копии беседы, не трогая видимую."""
    _list(monkeypatch, [_row('dup-1', 11, pane='dev:0.1', hidden=True),
                        _row('dup-1', 12, pane='dev:0.2', hidden=True),
                        _row('dup-1', 13, pane='dev:0.3', hidden=False)])
    assert close.claude_session_close_click('dup-1', hidden=True) == 'armed'
    assert close.claude_session_close_click('dup-1', hidden=True) == 'closed'
    assert calls['pane'] == ['dev:0.1', 'dev:0.2']


def test_hidden_click_lists_panes_tmux_refused(monkeypatch, calls):
    """`tmux` закрыл не всё — отказ перечисляет панели, что остались живы."""
    _list(monkeypatch, [_row('dup-1', 11, pane='dev:0.1', hidden=True),
                        _row('dup-1', 12, pane='dev:0.2', hidden=True)])
    monkeypatch.setattr(close, 'tmux_pane_kill', lambda pane: pane == 'dev:0.1')
    assert close.claude_session_close_click('dup-1', hidden=True) == 'armed'
    assert close.claude_session_close_click('dup-1', hidden=True) == 'tmux не закрыл панели dev:0.2'


def test_hidden_click_finds_copies_of_bg_session(monkeypatch, calls):
    """Окна, смотрящие в фоновую, — её скрытые копии: клик по id фоновой закрывает их панели."""
    _list(monkeypatch, [_row('win-1', 21, pane='dev:0.1', hidden=True, job='bg-1'),
                        _row('bg-1', 22, pane='', hidden=False, kind='bg')])
    assert close.claude_session_close_click('bg-1', hidden=True) == 'armed'
    assert close.claude_session_close_click('bg-1', hidden=True) == 'closed'
    assert calls['pane'] == ['dev:0.1'] and calls['kill'] == []


def test_hidden_arm_does_not_close_visible_twin(monkeypatch, calls):
    """Взвод скрытой строки — по своему ключу: клик по видимой строке той же беседы лишь взводится."""
    _list(monkeypatch, [_row('dup-1', 11, pane='dev:0.1', hidden=True)])
    _find(monkeypatch, _row('dup-1', 12, pane='dev:0.9'))
    assert close.claude_session_close_click('dup-1', hidden=True) == 'armed'
    assert close.claude_session_close_click('dup-1') == 'armed', 'видимый двойник не закрыт'
    assert close.claude_session_close_click('dup-1') == 'closed'
    assert calls['pane'] == ['dev:0.9']


def test_hidden_click_without_hidden_row_refuses(monkeypatch, calls):
    """Скрытой строки нет — нечего закрывать: беседу видно в другом окне, её не трогаем."""
    _list(monkeypatch, [_row('sess-a', 11, hidden=False)])
    assert close.claude_session_close_click('sess-a', hidden=True) == 'сессии sess-a нет среди живых'


def test_hidden_arm_is_not_read_by_a_plain_click(monkeypatch, calls):
    """Ключ `hidden:…` не подменяет взвод обычной строки: один клик её не закроет."""
    _find(monkeypatch, _row('dup-1', 12, pane='dev:0.9'))
    _list(monkeypatch, [_row('dup-1', 11, pane='dev:0.1', hidden=True)])
    close.claude_session_close_click('dup-1', hidden=True)
    assert close.claude_session_close_click('dup-1') == 'armed'
    assert calls['pane'] == []
