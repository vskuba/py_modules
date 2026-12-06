"""Тесты `claude_session_host`: в каком приложении видно сессию — по предкам процесса.

`/proc/<pid>/exe` и `tmux_clients` — двойники. Проверяется своя логика модуля: поиск приметы
приложения в пути исполняемого файла (ближайший предок важнее дальнего), регистронезависимость,
пропуск предков без `/proc`, переход к клиенту tmux вместо сервера.
"""
import pytest

import claude_.session.claude_session_host as host


@pytest.fixture(autouse=True)
def exes(monkeypatch):
    """Пути `exe` и цепочки предков — из словарей; нет записи — `FileNotFoundError`, как у мёртвого.

    Возвращается состояние двойников: `{'table': {pid: exe}, 'ancestors': {pid: [pid…]}, 'calls': […]}`.
    """
    state = {'table': {}, 'ancestors': {}, 'calls': []}
    real_readlink = host.os.readlink

    def readlink(path):
        parts = str(path).split('/')
        if len(parts) != 4 or parts[:2] != ['', 'proc'] or parts[3] != 'exe':
            return real_readlink(path)              # чужие вызовы — настоящие, двойник только для /proc
        state['calls'].append(path)
        if parts[2] not in state['table']:
            raise FileNotFoundError(2, 'No such file or directory', path)
        return state['table'][parts[2]]

    monkeypatch.setattr(host.os, 'readlink', readlink)
    monkeypatch.setattr(host, 'proc_ps_ancestors', lambda pid, *a: state['ancestors'].get(int(pid), []))
    return state


def _chain(exes, table, ancestors=None):
    exes['table'].update(table)
    exes['ancestors'] = ancestors or {}


def test_host_recognized_by_own_executable(exes):
    """Сессия запущена прямо из оболочки IDE — приложение видно по её исполняемому файлу."""
    _chain(exes, {'4242': '/snap/phpstorm/733/bin/phpstorm'})
    assert host.claude_session_host(4242) == 'PhpStorm'


def test_host_taken_from_ancestor_when_own_exe_unknown(exes):
    """Оболочка и tmux — не примета: ответ даёт предок, в чьей вкладке всё это живёт."""
    _chain(exes, {'4242': '/usr/bin/zsh', '700': '/usr/bin/tmux', '7': '/usr/libexec/gnome-terminal-server'},
           {4242: [700, 7]})          # `proc_ps_ancestors` отдаёт всю цепочку, от близкого к дальнему
    assert host.claude_session_host(4242) == 'Терминал'


def test_nearest_match_wins_over_ancestor(exes):
    """Кто ближе к сессии, тот и хозяин окна: kitty внутри PyCharm — это kitty."""
    _chain(exes, {'4242': '/usr/bin/kitty', '7': '/usr/share/pycharm/pycharm'}, {4242: [7]})
    assert host.claude_session_host(4242) == 'kitty'


def test_host_empty_when_no_app_recognized(exes):
    """Ни в одном предке приметы нет — пусто, а не первое приложение из списка."""
    _chain(exes, {'4242': '/usr/bin/bash', '7': '/usr/lib/systemd/systemd'}, {4242: [7]})
    assert host.claude_session_host(4242) == ''


def test_exe_path_matched_regardless_of_case(exes):
    """Путь сравнивается в нижнем регистре: `/usr/share/Code/Code` — это VS Code."""
    _chain(exes, {'4242': '/usr/share/Code/Code'})
    assert host.claude_session_host(4242) == 'VS Code'


def test_ancestors_without_proc_entry_are_skipped(exes):
    """Предок уже умер — `/proc/<pid>/exe` недоступен: цепочка идёт дальше, а не обрывается."""
    _chain(exes, {'4242': '/usr/bin/tmux', '7': '/usr/bin/wezterm'}, {4242: [6, 7]})
    assert host.claude_session_host(4242) == 'WezTerm'


def test_pid_may_come_as_string(exes):
    """`pid` приходит из файла сессии строкой — путь к `/proc` от этого не меняется."""
    _chain(exes, {'4242': '/usr/bin/rustrover'})
    assert host.claude_session_host('4242') == 'RustRover'


def test_marks_are_lowercase_because_paths_are_lowered():
    """Приметы ищутся в пути нижнего регистра: примета с заглавной никогда бы не сработала."""
    assert all(mark == mark.lower() for mark, _ in host.CLAUDE_SESSION_HOST_APPS)
    assert all(app for _, app in host.CLAUDE_SESSION_HOST_APPS), 'у каждой приметы есть имя'


# ————— сессия в tmux —————

def test_host_of_tmux_session_looks_at_its_client(exes, monkeypatch):
    """Сессия в tmux — потомок сервера, а не IDE: смотрится клиент, который её показывает."""
    _chain(exes, {'4242': '/usr/bin/tmux', '9': '/usr/bin/tmux', '7': '/usr/share/pycharm/pycharm'},
           {9: [7]})
    monkeypatch.setattr(host, 'tmux_clients', lambda: [{'session': 'dev', 'pid': 9}])
    assert host.claude_session_host(4242, 'dev') == 'PyCharm'
    assert '/proc/4242/exe' not in exes['calls'], 'процесс сессии не смотрим'


def test_host_of_tmux_session_without_client_is_empty(exes, monkeypatch):
    """Сессию tmux никто не показывает — приложения нет; `/proc` самого процесса не трогается."""
    _chain(exes, {'4242': '/usr/bin/tmux', '7': '/usr/share/pycharm/pycharm'}, {4242: [7]})
    monkeypatch.setattr(host, 'tmux_clients', lambda: [{'session': 'other', 'pid': 9}])
    assert host.claude_session_host(4242, 'dev') == ''
    assert exes['calls'] == []


def test_clients_may_be_passed_once_for_the_whole_table(exes, monkeypatch):
    """`clients` уже готов — tmux не дёргается на каждую строку таблицы."""
    _chain(exes, {'9': '/usr/bin/alacritty'})

    def no_tmux():
        raise AssertionError('спрашивать tmux не нужно')

    monkeypatch.setattr(host, 'tmux_clients', no_tmux)
    assert host.claude_session_host(4242, 'dev', clients=[{'session': 'dev', 'pid': 9}]) == 'Alacritty'


def test_tmux_clients_asked_once_per_call(exes, monkeypatch):
    """Без готового списка клиенты спрашиваются ровно один раз на вызов."""
    asked = []
    _chain(exes, {'9': '/usr/bin/tmux', '7': '/usr/lib/konsole'}, {9: [7]})

    def clients():
        asked.append(1)
        return [{'session': 'dev', 'pid': 9}]

    monkeypatch.setattr(host, 'tmux_clients', clients)
    assert host.claude_session_host(4242, 'dev') == 'Konsole'
    assert asked == [1]
