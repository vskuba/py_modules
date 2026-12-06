"""Тесты `whatsapp_listen` — офлайн: node и процессы подменены, ничего не запускается и не убивается.

Проверяется решение, а не механика: дублирует ли старт живого слушателя, отличает ли
мёртвый pid-файл от живого, ждёт ли сокет, честно ли сообщает о смерти и таймауте.
"""
import signal

import pytest

from whatsapp_ import whatsapp_listen as m


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    """Домой слушателя — временная папка; ожидание — 1 с, но нужные ветки решаются с первой итерации."""
    home = tmp_path / 'listen_home'
    monkeypatch.setattr(m, 'WHATSAPP_LISTEN_HOME', home)
    monkeypatch.setattr(m, 'WHATSAPP_LISTEN_WAIT', 1)
    return home


def _write_pid(home, pid_text):
    home.mkdir(parents=True, exist_ok=True)
    (home / 'whatsapp_listener.pid').write_text(pid_text)


class _FakeProc:
    """Заглушка Popen: код возврата из аргумента, сокет создаётся по требованию теста."""

    def __init__(self, poll_result=None, make_sock=None):
        self.pid = 4321
        self._poll = poll_result
        self.returncode = poll_result
        self._make_sock = make_sock

    def __call__(self, *argv, **kw):
        if self._make_sock:
            (m.WHATSAPP_LISTEN_HOME / 'whatsapp.sock').touch()
        return self

    def poll(self):
        return self._poll


# ————— _pid / alive —————

def test_no_pid_file_means_not_running(_home):
    assert m._pid() is None
    assert m.whatsapp_listen_alive() is False


def test_stale_or_garbage_pid_file_is_not_alive(_home, monkeypatch):
    """Мусор в pid-файле и мёртвый процесс — «не запущен», а не падение."""
    _write_pid(_home, 'не число')
    assert m._pid() is None

    def kill_boom(pid, sig):
        raise ProcessLookupError()
    monkeypatch.setattr(m.os, 'kill', kill_boom)
    _write_pid(_home, '424242\n')
    assert m._pid() is None and m.whatsapp_listen_alive() is False


def test_live_pid_file_means_alive(_home, monkeypatch):
    monkeypatch.setattr(m.os, 'kill', lambda pid, sig: None)
    _write_pid(_home, '24681')
    assert m._pid() == 24681 and m.whatsapp_listen_alive() is True


# ————— stop —————

def test_stop_of_not_running_is_ok_without_kill(_home, monkeypatch):
    def kill(*a):
        raise AssertionError('убивать нечего')
    monkeypatch.setattr(m.os, 'kill', kill)
    assert m.whatsapp_listen_stop() == {'ok': True, 'stopped': None}


def test_stop_terminates_live_listener(_home, monkeypatch):
    killed = []
    # sig=0 — это проверка живости из _pid, нас убийства интересуют.
    monkeypatch.setattr(m.os, 'kill', lambda pid, sig: killed.append((pid, sig)) if sig else None)
    _write_pid(_home, '24681')
    assert m.whatsapp_listen_stop() == {'ok': True, 'stopped': 24681}
    assert killed == [(24681, signal.SIGTERM)]


# ————— start —————

def test_start_of_running_listener_does_not_spawn_second(_home, monkeypatch):
    """Живой слушатель не дублируется: второе подключение выбило бы первое."""
    monkeypatch.setattr(m.os, 'kill', lambda pid, sig: None)
    monkeypatch.setattr(m.subprocess, 'Popen',
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError('не запускать второй')))
    _write_pid(_home, '24681')
    assert m.whatsapp_listen_start() == {'ok': True, 'pid': 24681, 'already': True}


def test_start_waits_for_socket_and_launches_detached(_home, monkeypatch):
    """Старт поднимает `node listen.mjs` отдельной сессией и ждёт, пока появится сокет."""
    seen = {}

    def fake_popen(argv, **kw):
        seen.update(argv=argv, kw=kw)
        return _FakeProc(make_sock=True)(argv, **kw)

    monkeypatch.setattr(m.subprocess, 'Popen', fake_popen)
    got = m.whatsapp_listen_start()
    assert got == {'ok': True, 'pid': 4321}
    assert seen['argv'] == ['node', 'listen.mjs']
    assert seen['kw']['cwd'] == m.WHATSAPP_LISTEN_BRIDGE and seen['kw']['start_new_session'] is True
    assert (_home / 'whatsapp_listener.log').exists()   # журнал слушателя — в его папке, не в cwd


def test_start_reports_listener_that_died(_home, monkeypatch):
    """Слушатель вышел сразу — назван код, сокет ждать незачем."""
    monkeypatch.setattr(m.subprocess, 'Popen', _FakeProc(poll_result=3))
    got = m.whatsapp_listen_start()
    assert got['ok'] is False and 'слушатель вышел (код 3)' in got['error']


def test_start_reports_socket_timeout(_home, monkeypatch):
    """Сокет не появился за отведённое время — явная ошибка, а не вечное ожидание."""
    monkeypatch.setattr(m, 'WHATSAPP_LISTEN_WAIT', 0)
    monkeypatch.setattr(m.subprocess, 'Popen', _FakeProc(poll_result=None))
    got = m.whatsapp_listen_start()
    assert got['ok'] is False and 'не открыл сокет' in got['error']
