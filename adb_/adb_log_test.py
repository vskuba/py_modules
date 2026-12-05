"""Тесты `adb_log`: сборка команд logcat и отказ фильтровать «не по чему» — без устройства.

`adb` не зовётся, `adb_run` только записывает аргументы: весь смысл модуля в том,
какая строка уйдёт на устройство. Проверяются `-d` (без него logcat не завершается),
фильтры уровня и тега, отбор по процессу и сообщения об ошибках.
"""
import subprocess
import sys
from pathlib import Path

import pytest

import adb_.adb_log as log_mod
from adb_.adb_log import (ADB_LOG_LEVELS, ADB_LOG_LINES, adb_log_clear, adb_log_crash,
                          adb_log_pid, adb_log_read)

REPO = Path(__file__).resolve().parents[1]


# ————— хвост журнала —————

def test_adb_log_read_always_dumps_and_exits(monkeypatch):
    """`-d` обязателен: без него logcat не завершается и вешает вызывающего до таймаута."""
    calls = _fake_run(monkeypatch)
    adb_log_read(serial='S1')
    assert calls == [(('shell', 'logcat', '-d', '-v', 'time', '-t', str(ADB_LOG_LINES)), 'S1')]


def test_adb_log_read_keeps_only_the_requested_tail(monkeypatch):
    """Размер хвоста уезжает целым числом — дробное число строк logcat не понимает."""
    calls = _fake_run(monkeypatch)
    adb_log_read(lines=50.7)
    assert calls[0][0][-1] == '50'


@pytest.mark.parametrize('level, mark', [('E', 'E'), ('e', 'E'), (' W ', 'W'), ('F', 'F')])
def test_adb_log_read_filters_by_level(level, mark, monkeypatch):
    """Уровень — одна буква фильтра `*:буква`; регистр и пробелы не важны."""
    calls = _fake_run(monkeypatch)
    adb_log_read(level=level)
    assert calls[0][0][-1] == f'*:{mark}'


def test_adb_log_read_unknown_level_lists_levels(monkeypatch):
    """Уровня из шести букв нет — отказ перечисляет допустимые, adb не вызывается."""
    calls = _fake_run(monkeypatch)
    with pytest.raises(ValueError, match='V, D, I, W, E, F'):
        adb_log_read(level='Q')
    assert calls == []


def test_adb_log_read_by_tag_mutes_everything_else(monkeypatch):
    """Фильтр по тегу глушит остальное `*:S` — иначе тег лишь добавляется к общему потоку."""
    calls = _fake_run(monkeypatch)
    adb_log_read(tag='MyApp')
    assert calls[0][0][-2:] == ('MyApp:V', '*:S')


def test_adb_log_read_tag_and_level_combined(monkeypatch):
    """Тег и уровень работают вместе: `Tag:E`, остальное выключено."""
    calls = _fake_run(monkeypatch)
    adb_log_read(tag='Crash', level='error')
    assert calls[0][0][-2:] == ('Crash:E', '*:S')


def test_adb_log_read_by_package_uses_process_id(monkeypatch):
    """Отбор по приложению идёт по номеру процесса, а не по имени в строке."""
    calls = _fake_run(monkeypatch, pids={'com.example': '4321\r\n'})
    adb_log_read(package='com.example', serial='S2')
    args, serial = calls[-1]
    assert '--pid=4321' in args and serial == 'S2'


def test_adb_log_read_of_stopped_package_never_reaches_logcat(monkeypatch):
    """Приложение не запущено — отказа достаточно, гонять общий буфер незачем."""
    calls = _fake_run(monkeypatch, pids={})
    with pytest.raises(RuntimeError, match='com.example'):
        adb_log_read(package='com.example')
    assert [args for args, _ in calls] == [('shell', 'pidof', '-s', 'com.example')]


# ————— буфер падений и очистка —————

def test_adb_log_crash_reads_separate_buffer(monkeypatch):
    """Падения — отдельный буфер `-b crash`, а не отфильтрованный общий."""
    calls = _fake_run(monkeypatch)
    adb_log_crash(lines=50)
    assert calls == [(('shell', 'logcat', '-d', '-b', 'crash', '-v', 'time', '-t', '50'), '')]


def test_adb_log_clear_empties_all_buffers(monkeypatch):
    """Очистка — `-c -b all`: после неё ищут причину действия, а не шум прошлых прогонов."""
    calls = _fake_run(monkeypatch)
    assert adb_log_clear(serial='S1') is None
    assert calls == [(('shell', 'logcat', '-c', '-b', 'all'), 'S1')]


# ————— номер процесса —————

def test_adb_log_pid_strips_console_noise(monkeypatch):
    """`pidof` отвечает с переводом строки — в фильтр уходит число."""
    _fake_run(monkeypatch, pids={'com.example': ' 4321\r\n'})
    assert adb_log_pid('com.example') == 4321


@pytest.mark.parametrize('answer', ['', 'pidof: failed', 'not found'])
def test_adb_log_pid_without_process_says_what_is_unfiltable(answer, monkeypatch):
    """Процесса нет — `RuntimeError` с именем пакета: фильтровать журнал не по чему."""
    _fake_run(monkeypatch, pids={'com.example': answer})
    with pytest.raises(RuntimeError, match='com.example'):
        adb_log_pid('com.example')


def test_adb_log_level_check_accepts_spoken_names():
    """Уровень ищется по первой букве: 'error' и 'E' — один и тот же фильтр."""
    assert [log_mod._level_check(name) for name in ('e', ' E', 'error', 'verbose')] == \
        ['E', 'E', 'E', 'V']
    assert set(ADB_LOG_LEVELS) == {'V', 'D', 'I', 'W', 'E', 'F'}


# ————— CLI —————

def test_adb_log_cli_bad_level_exits_before_calling_adb():
    """Буквы уровня из шести — код 1 и перечень уровней, adb не дёргается."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_log', 'read', '--level', 'Q'],
                          cwd=str(REPO), env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and 'ошибка:' in proc.stderr and 'V, D, I, W, E, F' in proc.stderr


# ————— подставные —————


def _fake_run(monkeypatch, pids: dict | None = None, out: str = '01-01 00:00:00 I/tag: ok') -> list:
    """Журнал adb-вызовов; `pidof` отвечает по пакету, остальное — строкой журнала."""
    calls: list = []

    def run(*args, serial: str = '', **kwargs):
        calls.append((args, serial))
        if args[:3] == ('shell', 'pidof', '-s'):
            return (pids or {}).get(args[3], '')
        return out

    monkeypatch.setattr(log_mod, 'adb_run', run)
    return calls
