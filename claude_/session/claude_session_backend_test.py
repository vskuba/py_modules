"""Тесты `claude_session_backend`: просьба сменить бэкенд — имя, родитель, файл, сигнал — офлайн.

`/proc` подменён фиктивной файловой системой, каталог просьб — в `tmp_path`, `os.kill` —
двойник: проверяется своя логика модуля (имя бэкенда, поиск обёртки-родителя, атомарная
кладка просьбы, разбор `stat`/`comm`/`environ`), а не живые процессы.
"""
import builtins
import signal
from io import BytesIO, StringIO

import pytest

import claude_.session.claude_session_backend as backend

REAL_OPEN = builtins.open


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Просьбы — в tmp, сигналы — в журнал; живого `~/.cache` и живых процессов нет."""
    monkeypatch.setattr(backend, 'CLAUDE_SESSION_BACKEND_DIR', str(tmp_path / 'backends'))
    sent = []
    monkeypatch.setattr(backend.os, 'kill', lambda pid, sig: sent.append((pid, sig)))
    return sent


# ————— просьба сменить бэкенд —————

def test_request_writes_backend_file_and_signals_wrapper(tmp_path, monkeypatch, sandbox):
    """Обёртка найдена — имя бэкенда лежит в файле по pid обёртки, ей послан SIGUSR1."""
    monkeypatch.setattr(backend, '_claude_session_backend_parent', lambda pid: 4321)
    assert backend.claude_session_backend_request(12345, 'qwen') == ''
    with open(tmp_path / 'backends' / '4321', encoding='utf-8') as handle:
        assert handle.read() == 'qwen'
    assert sandbox == [(4321, signal.SIGUSR1)]
    assert not list((tmp_path / 'backends').glob('*.tmp')), 'черновой файл не убран'


def test_request_rejects_name_that_is_not_an_identifier(sandbox):
    """Имя бэкенда — только идентификатор: с пробелом, точкой или слэшем — отказ без сигнала."""
    for bad in ('', 'qwen pro', 'q.wen', '../etc', 'qwen;rm'):
        assert 'неизвестное имя бэкенда' in backend.claude_session_backend_request(1, bad), bad
    assert sandbox == []


def test_request_refuses_bare_claude_without_wrapper(monkeypatch, sandbox):
    """Голый `claude` (не под обёрткой) переключить нечем — отказ, сигнал никому не шёл."""
    monkeypatch.setattr(backend, '_claude_session_backend_parent', lambda pid: 0)
    reason = backend.claude_session_backend_request(999_999, 'claude')
    assert 'не под claude-shell' in reason and 'перезапустить его некому' in reason
    assert sandbox == []


def test_request_reports_wrapper_that_refused_the_signal(monkeypatch, sandbox):
    """Обёртка не приняла сигнал — отказ словами с pid, а не молчание с несделанной просьбой."""
    monkeypatch.setattr(backend, '_claude_session_backend_parent', lambda pid: 4321)

    def refuse(pid, sig):
        raise ProcessLookupError(3, 'No such process')

    monkeypatch.setattr(backend.os, 'kill', refuse)
    reason = backend.claude_session_backend_request(12345, 'qwen')
    assert '4321' in reason and 'не принял сигнал' in reason


# ————— обёртка забирает просьбу —————

def test_take_returns_request_once_and_removes_file(tmp_path):
    """Просьба читается один раз: второй заход — пусто, файла на диске не осталось."""
    folder = tmp_path / 'backends'
    folder.mkdir(parents=True)
    (folder / '4321').write_text('qwen\n', encoding='utf-8')
    assert backend.claude_session_backend_take(4321) == 'qwen'
    assert backend.claude_session_backend_take(4321) == ''
    assert not (folder / '4321').exists()


def test_take_without_request_is_empty():
    """Просьбы нет — пусто, а не исключение: обёртка зовёт это на каждый сигнал."""
    assert backend.claude_session_backend_take(999_999) == ''


# ————— обёртка-родитель по /proc —————

def _fake_proc(monkeypatch, files):
    """Фиктивный `/proc`: чтение путей из `files` (bytes — как настоящий `environ`)."""
    def fake_open(path, mode='r', **kwargs):
        if path not in files:
            raise FileNotFoundError(2, 'No such file or directory', path)
        data = files[path]
        return BytesIO(data) if 'b' in mode else StringIO(data)

    monkeypatch.setattr(builtins, 'open', fake_open)


def test_parent_finds_wrapper_by_comm_and_mark(monkeypatch):
    """Родитель — `claude-shell` с отметкой в окружении `claude`: его pid и есть ответ."""
    _fake_proc(monkeypatch, {
        '/proc/12345/stat': '12345 (claude) S 4321 12345 12345 0 -1 4194304 1 1 0 0 0 0 0 0 20 0 1 0 999',
        '/proc/4321/comm': 'claude-shell\n',
        '/proc/12345/environ': b'PATH=/usr/bin\0CLAUDE_SHELL_BACKEND=claude\0HOME=/home/u\0',
    })
    assert backend._claude_session_backend_parent(12345) == 4321


def test_parent_of_plain_shell_is_zero(monkeypatch):
    """Родитель — обычная оболочка, не обёртка: переключать некому."""
    _fake_proc(monkeypatch, {
        '/proc/12345/stat': '12345 (claude) S 700 700 700 0 -1 4194304 1 1 0 0 0 0 0 0 20 0 1 0 999',
        '/proc/700/comm': 'bash\n',
        '/proc/12345/environ': b'CLAUDE_SHELL_BACKEND=claude\0',
    })
    assert backend._claude_session_backend_parent(12345) == 0


def test_parent_of_wrapper_without_mark_is_zero(monkeypatch):
    """Обёртка старше обработчика SIGUSR1 (отметки в окружении нет): сигнал убил бы сессию."""
    _fake_proc(monkeypatch, {
        '/proc/12345/stat': '12345 (claude) S 4321 12345 12345 0 -1 4194304 1 1 0 0 0 0 0 0 20 0 1 0 999',
        '/proc/4321/comm': 'claude-shell\n',
        '/proc/12345/environ': b'PATH=/usr/bin\0HOME=/home/u\0',
    })
    assert backend._claude_session_backend_parent(12345) == 0


def test_parent_of_missing_or_dead_process_is_zero(monkeypatch):
    """Ни `/proc`, ни pid не прочитались — 0, без исключения наружу."""
    _fake_proc(monkeypatch, {})
    assert backend._claude_session_backend_parent(12345) == 0
    _fake_proc(monkeypatch, {'/proc/12345/stat': 'мусор вместо stat'})
    assert backend._claude_session_backend_parent(12345) == 0


def test_pid_may_come_as_a_string(monkeypatch):
    """pid приходит из статусной строки строкой — разбор `/proc` от этого не ломается."""
    _fake_proc(monkeypatch, {
        '/proc/12345/stat': '12345 (claude) S 4321 12345 12345 0 -1 4194304 1 1 0 0 0 0 0 0 20 0 1 0 999',
        '/proc/4321/comm': 'claude-shell\n',
        '/proc/12345/environ': b'CLAUDE_SHELL_BACKEND=claude\0',
    })
    assert backend._claude_session_backend_parent('12345') == 4321
