"""Тесты `adb_`: сборка команды, разбор вывода adb, перевод отказов в понятные ошибки — офлайн.

`subprocess.run` подставной: живое здесь — разбор `devices`, `wm size`, паспорта
устройства и текстов ошибок. CLI — дымовой прогон через `runpy` на том же подставном
subprocess, без adb и устройства.
"""
import json
import runpy
import subprocess
import sys
import warnings
from types import SimpleNamespace

import pytest

import adb_.adb_ as adb_mod
from adb_.adb_ import (ADB_INFO_MARK, ADB_INFO_SHELL, _adb_cmd, _density, _prop,
                       _sizes, adb_capture, adb_capture_save, adb_device_info,
                       adb_devices, adb_run, adb_run_bytes, adb_screen_size)


# ————— сборка команды —————

def test_cmd_without_serial_is_bare_adb():
    assert _adb_cmd('') == ['adb']


def test_cmd_with_serial_adds_dash_s():
    assert _adb_cmd('R58M12ABC') == ['adb', '-s', 'R58M12ABC']


# ————— adb_run: успех и перевод отказов —————

def test_run_returns_stdout_on_zero(monkeypatch):
    seen = _patch_run(monkeypatch, stdout='ok\n')
    assert adb_run('shell', 'getprop', 'x') == 'ok\n'
    assert seen['cmd'] == ['adb', 'shell', 'getprop', 'x']


def test_run_with_serial_prepends_dash_s(monkeypatch):
    seen = _patch_run(monkeypatch)
    adb_run('shell', 'wm', 'size', serial='ABC123')
    assert seen['cmd'] == ['adb', '-s', 'ABC123', 'shell', 'wm', 'size']


def test_run_error_prefers_stderr(monkeypatch):
    """adb пишет причину то в stderr, то в stdout — ошибка обязана быть с текстом."""
    _patch_run(monkeypatch, rc=1, stderr='error: device offline')
    with pytest.raises(RuntimeError, match='device offline'):
        adb_run('shell', 'input', 'tap', '1', '2')


def test_run_error_falls_back_to_stdout(monkeypatch):
    _patch_run(monkeypatch, rc=1, stdout='adb: device not found')
    with pytest.raises(RuntimeError, match='device not found'):
        adb_run('shell', 'ls')


def test_run_truncates_error_text(monkeypatch):
    _patch_run(monkeypatch, rc=1, stderr='x' * 500)
    with pytest.raises(RuntimeError) as err:
        adb_run('shell', 'ls')
    assert len(str(err.value)) < 300


def test_run_missing_binary_explains_path(monkeypatch):
    """adb не установлен — подсказка про android-tools, а не голо FileNotFoundError."""
    _patch_run(monkeypatch, raises=FileNotFoundError())
    with pytest.raises(RuntimeError, match='adb не найден в PATH'):
        adb_run('devices')


def test_run_timeout_explains(monkeypatch):
    _patch_run(monkeypatch, raises=subprocess.TimeoutExpired('adb shell logcat', 5))
    with pytest.raises(RuntimeError, match='не ответил за 5 с'):
        adb_run('shell', 'logcat', timeout=5)


# ————— adb_run_bytes —————

def test_run_bytes_returns_stdout_on_zero(monkeypatch):
    _patch_run(monkeypatch, out=b'\x89PNG bytes')
    assert adb_run_bytes('exec-out', 'screencap', '-p') == b'\x89PNG bytes'


def test_run_bytes_error_survives_undecodable_stderr(monkeypatch):
    """Бинарный режим: stderr может быть мусором — декодирование без падения."""
    _patch_run(monkeypatch, rc=1, out=b'', err=b'\xff\xfe boom')
    with pytest.raises(RuntimeError, match='boom'):
        adb_run_bytes('exec-out', 'tar')


# ————— список устройств —————

def test_devices_skips_header_and_dead_rows(monkeypatch):
    """Из `adb devices` берутся строки состояния device: заголовок, offline, unauthorized — мимо."""
    _patch_run(monkeypatch, stdout=(
        'List of devices attached\n'
        'R58M123\tdevice\n'
        'EMULATOR\tdevice offline\n'
        'ZZ9\tunauthorized\n'
        '\n'))
    assert adb_devices() == ['R58M123']


def test_devices_empty_when_none_attached(monkeypatch):
    _patch_run(monkeypatch, stdout='List of devices attached\n\n')
    assert adb_devices() == []


# ————— снимок экрана —————

def test_screencap_rejects_non_png(monkeypatch):
    """adb вернул не PNG (спящий экран, экранирование) — внятная ошибка, не битый кадр."""
    monkeypatch.setattr(adb_mod, 'adb_run_bytes', lambda *a, **k: b'deadbeef')
    with pytest.raises(RuntimeError, match='не похож на PNG'):
        adb_mod._screencap_png('')


def test_screencap_accepts_png_magic(monkeypatch):
    monkeypatch.setattr(adb_mod, 'adb_run_bytes', lambda *a, **k: b'\x89PNG\r\n\x1a\n rest')
    assert adb_mod._screencap_png('').startswith(b'\x89PNG')


def test_capture_normalizes_through_lazy_vision_import(monkeypatch):
    """`adb_capture` гонит PNG через ai_vision_normalize — импорт ленив и параметр max_side доходит."""
    calls = []
    monkeypatch.setattr(adb_mod, 'adb_run_bytes', lambda *a, **k: b'\x89PNG png')

    def normalize(payload, max_side=0):
        calls.append((payload, max_side))
        return b'JPEG'
    # сам `ai_vision` тяжёлый (тянет реестр провайдеров) — в подмену кладём только нужную функцию
    monkeypatch.setitem(sys.modules, 'ai.vision.ai_vision',
                        SimpleNamespace(ai_vision_normalize=normalize))
    assert adb_capture(max_side=1024) == b'JPEG'
    assert calls == [(b'\x89PNG png', 1024)]


def test_capture_save_writes_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(adb_mod, 'adb_capture', lambda serial='': b'JPEG')
    path = tmp_path / 'shot.jpg'
    assert adb_capture_save(str(path)) == str(path)
    assert path.read_bytes() == b'JPEG'


# ————— разбор wm size / wm density / getprop —————

def test_sizes_takes_physical_when_no_override():
    assert _sizes('Physical size: 1080x2400\n') == (1080, 2400)


def test_sizes_prefers_override():
    """При включённом масштабировании действует Override — он назван последним."""
    out = 'Physical size: 1080x2400\nOverride size: 720x1600\n'
    assert _sizes(out) == (720, 1600)


def test_sizes_unparsable_raises():
    with pytest.raises(RuntimeError, match='wm size'):
        _sizes('Unable to parse command')


def test_density_prefers_override():
    assert _density('Physical density: 440\nOverride density: 420') == 420


def test_density_unparsable_raises():
    with pytest.raises(RuntimeError, match='wm density'):
        _density('nope')


def test_prop_trims_and_maps_missing():
    """Несуществующее свойство getprop отдаёт '?' — сводим к пустой строке."""
    assert _prop('  Pixel 7 \n') == 'Pixel 7'
    assert _prop('?') == ''
    assert _prop(' ?\r\n') == ''


def test_screen_size_parses_wm_size(monkeypatch):
    monkeypatch.setattr(adb_mod, 'adb_run',
                        lambda *a, **k: 'Physical size: 1080x2340\n')
    assert adb_screen_size() == (1080, 2340)


# ————— паспорт устройства —————

def _info_output(model='Pixel 7', android='14', sdk='34',
                 size='Physical size: 1080x2400', density='Physical density: 420'):
    return ADB_INFO_MARK.join((model, android, sdk, size + '\n', density))


def test_device_info_is_one_command(monkeypatch):
    seen = []
    monkeypatch.setattr(adb_mod, 'adb_run',
                        lambda *a, **k: seen.append(a) or _info_output())
    info = adb_device_info()
    assert len(seen) == 1 and seen[0][:2] == ('shell', ADB_INFO_SHELL)
    assert info == {'model': 'Pixel 7', 'android': '14', 'sdk': '34',
                    'width': 1080, 'height': 2400, 'density': 420}


def test_device_info_missing_prop_becomes_empty(monkeypatch):
    """getprop '?' — пустая строка в паспорте, а не '?' и не падение."""
    monkeypatch.setattr(adb_mod, 'adb_run', lambda *a, **k: _info_output(android='?'))
    assert adb_device_info()['android'] == ''


def test_device_info_override_size_wins(monkeypatch):
    monkeypatch.setattr(
        adb_mod, 'adb_run',
        lambda *a, **k: _info_output(size='Physical size: 1080x2400\nOverride size: 720x1280'))
    info = adb_device_info()
    assert (info['width'], info['height']) == (720, 1280)


def test_device_info_garbage_raises(monkeypatch):
    monkeypatch.setattr(adb_mod, 'adb_run', lambda *a, **k: 'error: device offline')
    with pytest.raises(RuntimeError, match='не разобран'):
        adb_device_info()


def test_device_info_bad_size_raises(monkeypatch):
    monkeypatch.setattr(adb_mod, 'adb_run', lambda *a, **k: _info_output(size='oops'))
    with pytest.raises(RuntimeError, match='wm size'):
        adb_device_info()


# ————— CLI —————

def _cli(monkeypatch, argv):
    """Прогнать CLI модуля через runpy: точь-в-точь запуск `python -m adb_.adb_ …`."""
    monkeypatch.setattr(sys, 'argv', ['adb_.adb_'] + argv)
    with warnings.catch_warnings():
        # runpy ругается на уже импортированный модуль — нам пересборка не мешает
        warnings.simplefilter('ignore', RuntimeWarning)
        runpy.run_module('adb_.adb_', run_name='__main__')


def test_cli_devices_lists_only_live_serials(monkeypatch, capsys):
    _patch_run(monkeypatch, stdout='List of devices attached\nABC\tdevice\nDEF\toffline\n')
    _cli(monkeypatch, ['devices'])
    out = capsys.readouterr().out
    assert out.strip() == 'ABC'


def test_cli_info_json_is_machine_readable(monkeypatch, capsys):
    _patch_run(monkeypatch, stdout=_info_output())
    _cli(monkeypatch, ['info', '--json'])
    info = json.loads(capsys.readouterr().out)
    assert info['model'] == 'Pixel 7' and info['width'] == 1080 and info['density'] == 420


def test_cli_failure_exits_with_error_text(monkeypatch):
    _patch_run(monkeypatch, rc=1, stderr='error: no devices/emulators found')
    with pytest.raises(SystemExit, match='no devices'):
        _cli(monkeypatch, ['devices'])


# ————— подставные —————

def _patch_run(monkeypatch, rc=0, stdout='', stderr='', out=None, err='', raises=None):
    """Подменный `subprocess.run`: запоминает команду, отвечает или бросает заданное.

    text=True (`adb_run`) — stdout/stderr строки; text=False (`adb_run_bytes`) — байты.
    """
    seen = {'cmd': None}

    def fake_run(cmd, capture_output=True, timeout=None, text=True):
        if raises:
            raise raises
        seen['cmd'] = list(cmd)
        if text:
            return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr=stderr)
        return subprocess.CompletedProcess(
            cmd, rc,
            stdout=out if out is not None else stdout.encode(),
            stderr=err if err else stderr.encode())
    monkeypatch.setattr(subprocess, 'run', fake_run)
    return seen
