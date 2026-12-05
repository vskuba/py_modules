"""Тесты `adb_emu`: поиск AVD среди устройств, ожидание загрузки, бинарь эмулятора — офлайн.

Ни `emulator`, ни `adb` не зовутся: `adb devices` и `adb run` отдают заранее
написанные ответы, запуск бинаря подменён, время идёт по `sleep`. Проверяются
решения: какой сериал считать своим AVD, считается ли эмулятор загруженным, куда
класть лог и что делать, если устройство не исчезло после `emu kill`.
"""
import os
from types import SimpleNamespace

import pytest

import adb_.adb_emu as emu_mod
from adb_.adb_emu import (ADB_EMU_HEADLESS_ARGS, adb_emu_kill, adb_emu_ready, adb_emu_sleep,
                          adb_emu_up)


# ————— какой сериал считать эмулятором —————

def test_adb_emu_serials_keeps_only_emulators(monkeypatch):
    """Физический телефон эмулятором не считается, даже вися рядом в `adb devices`."""
    _fake_devices(monkeypatch, [['emulator-5554', 'RZ8T12ME', 'emulator-5556']])
    assert emu_mod._emu_serials() == ['emulator-5554', 'emulator-5556']


def test_adb_emu_serial_takes_avd_name_from_first_line(monkeypatch):
    """Консоль отвечает «имя\\r\\nOK» — сравнивается первая строка, а не ответ целиком."""
    _fake_devices(monkeypatch, [['emulator-5554', 'emulator-5556']])
    calls = _fake_run(monkeypatch, {('emu', 'avd', 'name'):
                                    _by_serial({'emulator-5554': 'other_avd\r\nOK',
                                                'emulator-5556': 'reserve_avd\r\nOK'})})
    assert emu_mod._emu_serial('reserve_avd') == 'emulator-5556'
    assert [args for args, _ in calls] == [('emu', 'avd', 'name')] * 2


def test_adb_emu_serial_of_other_name_is_empty(monkeypatch):
    """Чужой AVD запущен, но не этот: сериала нет — и поднимать будет другой эмулятор."""
    _fake_devices(monkeypatch, [['emulator-5554']])
    _fake_run(monkeypatch, {('emu', 'avd', 'name'): 'pixel_api\r\nOK'})
    assert emu_mod._emu_serial('reserve_avd') == ''


def test_adb_emu_serial_without_name_asks_nothing(monkeypatch):
    """Имени нет — ни одного `adb emu avd name`: опрос всех устройств ничего не решает."""
    _fake_devices(monkeypatch, [['emulator-5554']])
    calls = _fake_run(monkeypatch, {('emu', 'avd', 'name'): 'reserve_avd\r\nOK'})
    assert emu_mod._emu_serial('') == '' and calls == []


# ————— запуск —————

def test_adb_emu_up_reuses_running_avd(monkeypatch, tmp_path):
    """Уже запущенный AVD — не второй экземпляр: сериал отдан как есть, бинарь не трогали."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [['emulator-5554']])
    _fake_run(monkeypatch, {('emu', 'avd', 'name'): 'reserve_avd\r\nOK',
                             ('shell', 'getprop', 'sys.boot_completed'): '1'})
    sub = _fake_subprocess(monkeypatch, which='')
    log = os.path.join(str(tmp_path), 'adb_emu_reserve_avd.log')
    assert adb_emu_up('reserve_avd') == {'serial': 'emulator-5554', 'started': False, 'log': log}
    assert sub.popen_calls == []


def test_adb_emu_up_waits_for_boot_not_for_transport(monkeypatch, tmp_path):
    """`adb devices` показывает эмулятор раньше, чем он загрузится: ждём `sys.boot_completed`."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [['emulator-5554']])
    _fake_run(monkeypatch, {('emu', 'avd', 'name'): 'reserve_avd\r\nOK',
                            ('shell', 'getprop', 'sys.boot_completed'): _next(['0', '0', '1'])})
    assert adb_emu_up('reserve_avd', timeout=60)['serial'] == 'emulator-5554'


def test_adb_emu_up_boot_timeout_names_serial_and_limit(monkeypatch, tmp_path):
    """Транспорт есть, загрузки нет — `TimeoutError`, а не работа по чёрному экрану."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [['emulator-5554']])
    _fake_run(monkeypatch, {('emu', 'avd', 'name'): 'reserve_avd\r\nOK',
                            ('shell', 'getprop', 'sys.boot_completed'): '0'})
    with pytest.raises(TimeoutError, match='emulator-5554'):
        adb_emu_up('reserve_avd', timeout=5)


def test_adb_emu_up_cold_start_launches_headless_and_waits_for_device(monkeypatch, tmp_path):
    """Своего устройства нет — эмулятор стартует в своей сессии, сериал ждём из новых."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [[], [], ['emulator-5554']])
    _fake_run(monkeypatch, {('shell', 'getprop', 'sys.boot_completed'): '1'})
    sub = _fake_subprocess(monkeypatch, which='/opt/emulator')
    monkeypatch.setattr(emu_mod, '_emu_binary', lambda: '/opt/emulator')
    result = adb_emu_up('reserve_avd', timeout=30)
    (args, kwargs), = sub.popen_calls
    assert args == ['/opt/emulator', '-avd', 'reserve_avd', *ADB_EMU_HEADLESS_ARGS]
    assert kwargs['start_new_session'] is True, 'эмулятор обязан пережить вызывающий процесс'
    assert result['serial'] == 'emulator-5554' and result['started'] is True
    assert os.path.isfile(result['log']), 'лог запуска пишется, иначе падение нечем объяснить'


def test_adb_emu_up_window_keeps_audio_flag_only(monkeypatch, tmp_path):
    """`headless=False` снимает оконные флаги, `-no-audio` остаётся: звук в CI не нужен."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [[], [], ['emulator-5554']])
    _fake_run(monkeypatch, {('shell', 'getprop', 'sys.boot_completed'): '1'})
    monkeypatch.setattr(emu_mod, '_emu_binary', lambda: '/opt/emulator')
    sub = _fake_subprocess(monkeypatch, which='')
    adb_emu_up('reserve_avd', headless=False, timeout=30)
    assert sub.popen_calls[0][0] == ['/opt/emulator', '-avd', 'reserve_avd', '-no-audio']


def test_adb_emu_up_timeout_points_to_the_log(monkeypatch, tmp_path):
    """Устройство так и не встало — в ошибке потолок ожидания и путь к логу запуска."""
    _clock(monkeypatch)
    _tempdir(monkeypatch, tmp_path)
    _fake_devices(monkeypatch, [[]])
    _fake_run(monkeypatch, {})
    monkeypatch.setattr(emu_mod, '_emu_binary', lambda: '/opt/emulator')
    _fake_subprocess(monkeypatch, which='')
    with pytest.raises(TimeoutError) as err:
        adb_emu_up('reserve_avd', timeout=5)
    assert '5 c' in str(err.value) and str(tmp_path / 'adb_emu_reserve_avd.log') in str(err.value)


# ————— выключение —————

def test_adb_emu_kill_of_stopped_emulator_says_so(monkeypatch):
    """Гасить нечего — `RuntimeError` с именем AVD, а не молчаливый «готово»."""
    _clock(monkeypatch)
    _fake_devices(monkeypatch, [[]])
    calls = _fake_run(monkeypatch, {})
    with pytest.raises(RuntimeError, match='reserve_avd'):
        adb_emu_kill(name='reserve_avd')
    assert calls == [], 'раз эмулятора нет — и `adb emu kill` уходить некуда'


def test_adb_emu_kill_waits_for_device_to_disappear(monkeypatch):
    """`emu kill` асинхронный: выключением считается исчезновение из `adb devices`."""
    _clock(monkeypatch)
    _fake_devices(monkeypatch, [['emulator-5554'], []])
    calls = _fake_run(monkeypatch, {})
    adb_emu_kill(serial='emulator-5554')
    assert calls == [(('emu', 'kill'), 'emulator-5554')]


def test_adb_emu_kill_timeout_when_emulator_stays(monkeypatch):
    """Устройство не отдалось — `TimeoutError` с сериалом, а не висящий прогон."""
    _clock(monkeypatch)
    _fake_devices(monkeypatch, [['emulator-5554']])
    _fake_run(monkeypatch, {})
    with pytest.raises(TimeoutError, match='emulator-5554'):
        adb_emu_kill(serial='emulator-5554')


def test_adb_emu_kill_finds_serial_by_avd_name(monkeypatch):
    """Имя вместо сериала: сначала поиск по `avd name`, потом выключение найденного."""
    _clock(monkeypatch)
    _fake_devices(monkeypatch, [['emulator-5554', 'emulator-5556'], ['emulator-5554']])
    calls = _fake_run(monkeypatch, {('emu', 'avd', 'name'):
                                    _by_serial({'emulator-5554': 'other\r\nOK',
                                                'emulator-5556': 'reserve_avd\r\nOK'})})
    adb_emu_kill(name='reserve_avd')
    assert (('emu', 'kill'), 'emulator-5556') in calls


# ————— сон экрана —————

def test_adb_emu_ready_wakes_then_disables_sleep(monkeypatch):
    """Порядок имеет значение: разбудить, потом запретить сон, затем поднять ключгард."""
    woken = []
    monkeypatch.setattr(emu_mod, 'adb_input_wake', lambda serial='': woken.append(serial))
    calls = _fake_run(monkeypatch, {})
    adb_emu_ready(serial='S1')
    assert woken == ['S1']
    assert [args for args, _ in calls] == [('shell', 'svc', 'power', 'stayon', 'true'),
                                           ('shell', 'wm', 'dismiss-keyguard')]


def test_adb_emu_sleep_returns_power_to_the_system(monkeypatch):
    """После проверок сон возвращают: leftover `stayon true` сажает батарею."""
    calls = _fake_run(monkeypatch, {})
    adb_emu_sleep()
    assert [args for args, _ in calls] == [('shell', 'svc', 'power', 'stayon', 'false')]


# ————— где искать бинарь —————

def test_adb_emu_binary_from_path_wins(monkeypatch):
    """`which` нашёл бинарь — переменные SDK не читаются вовсе."""
    monkeypatch.setenv('ANDROID_HOME', '/nonexistent-sdk')
    sub = _fake_subprocess(monkeypatch, which='/opt/emulator/emulator\n')
    assert emu_mod._emu_binary() == '/opt/emulator/emulator'


def test_adb_emu_binary_falls_back_to_android_home(monkeypatch, tmp_path):
    """В PATH бинаря нет — берётся `ANDROID_HOME/emulator/emulator`, если он исполняемый."""
    binary = tmp_path / 'sdk' / 'emulator' / 'emulator'
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/sh\n')
    binary.chmod(0o755)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('ANDROID_HOME', str(tmp_path / 'sdk'))
    monkeypatch.delenv('ANDROID_SDK_ROOT', raising=False)
    _fake_subprocess(monkeypatch, which='', rc=1)
    assert emu_mod._emu_binary() == str(binary)


def test_adb_emu_binary_missing_lists_places_checked(monkeypatch, tmp_path):
    """Бинаря нет нигде — ошибка перечисляет, где именно искали."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('ANDROID_HOME', raising=False)
    monkeypatch.delenv('ANDROID_SDK_ROOT', raising=False)
    _fake_subprocess(monkeypatch, which='', rc=1)
    with pytest.raises(RuntimeError, match='ANDROID_HOME'):
        emu_mod._emu_binary()


# ————— подставные —————


class _Clock:
    """Часы теста: `sleep` передвигает стрелку, `monotonic` её показывает."""

    def __init__(self, start: float = 1_000.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Sub:
    """Подставный `subprocess`: ответ `which` и запись вызовов `Popen`."""

    STDOUT = -1

    def __init__(self, stdout: str = '', rc: int = 0):
        self.stdout, self.rc, self.popen_calls = stdout, rc, []

    def run(self, args, **kwargs):
        return SimpleNamespace(returncode=self.rc, stdout=self.stdout)

    def Popen(self, args, **kwargs):
        self.popen_calls.append((list(args), kwargs))
        return None


def _clock(monkeypatch):
    monkeypatch.setattr(emu_mod, 'time', _Clock())


def _tempdir(monkeypatch, tmp_path):
    """`tempfile.gettempdir()` — в `tmp_path`: `gettempdir` кэшируется на весь процесс."""
    monkeypatch.setattr(emu_mod, 'tempfile', SimpleNamespace(gettempdir=lambda: str(tmp_path)))


def _fake_devices(monkeypatch, states: list):
    """`adb devices`: список устройств по одному на опрос, последний повторяется."""
    asked = []

    def devices():
        state = states[min(len(asked), len(states) - 1)]
        asked.append(1)
        return list(state)

    monkeypatch.setattr(emu_mod, 'adb_devices', devices)
    return asked


def _fake_run(monkeypatch, table: dict) -> list:
    """Ответы adb по началу команды; возвращает журнал вызовов `((args, serial), ...)`."""
    calls: list = []

    def run(*args, serial: str = '', **kwargs):
        calls.append((args, serial))
        for prefix, value in table.items():
            if args[:len(prefix)] == prefix:
                return value(*args, serial=serial) if callable(value) else value
        return ''

    monkeypatch.setattr(emu_mod, 'adb_run', run)
    return calls


def _by_serial(mapping: dict):
    """Ответ по сериалу вызова — у каждого эмулятора своё имя AVD."""
    return lambda *args, serial='': mapping.get(serial, '')


def _next(values: list):
    """Ответы по очереди, последний повторяется — так скрипт не зависит от числа опросов."""
    seen = []

    def answer(*args, **kwargs):
        value = values[min(len(seen), len(values) - 1)]
        seen.append(1)
        return value

    return answer


def _fake_subprocess(monkeypatch, which: str = '', rc: int = 0) -> _Sub:
    sub = _Sub(which, rc)
    monkeypatch.setattr(emu_mod, 'subprocess', sub)
    return sub
