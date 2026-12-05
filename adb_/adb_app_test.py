"""Тесты `adb_app`: разбор dumpsys/am/pm вывода, решения запуска и установки — офлайн.

`adb_run` подменный: живое — регулярки фокуса, версии, разбор отказов `am start`,
`monkey` и `adb install`. Время в ожидании — подменные часы, без реальных секунд.
"""
import shlex
import time

import pytest

import adb_.adb_app as app_mod
from adb_.adb_app import (_component_parse, adb_app_clear, adb_app_current,
                          adb_app_install, adb_app_list, adb_app_pull_apk,
                          adb_app_start, adb_app_stop, adb_app_version, adb_app_wait)


# ————— строка фокуса —————

def test_component_full_names():
    line = '  mCurrentFocus=Window{1a2b3c u0 com.example.app/com.example.app.MainActivity}'
    assert _component_parse(line) == {'package': 'com.example.app',
                                      'activity': 'com.example.app.MainActivity'}


def test_component_short_activity_expands():
    """Короткая запись `пакет/.Экран` — своя активность пакета, разворачиваем в полное имя."""
    assert _component_parse('mFocusedApp=com.android.settings/.Settings') == \
        {'package': 'com.android.settings', 'activity': 'com.android.settings.Settings'}


def test_component_null_line_gives_nothing():
    assert _component_parse('  mCurrentFocus=null') == {}
    assert _component_parse('mCurrentFocus=Window{1234 u0 NotificationShade}') == {}


# ————— adb_app_current —————

def test_current_reads_focus_line(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        '  mCurrentFocus=Window{abc u0 ua.gov.diia.app/ua.gov.diia.app.MainActivity}\n'
        '  mFocusedApp=AppWindowToken{def token=Token{1 other/.X}}\n'))
    assert adb_app_current()['package'] == 'ua.gov.diia.app'


def test_current_falls_to_focused_app_when_focus_null(monkeypatch):
    """mCurrentFocus=null (шторка, замок) — берём mFocusedApp, а не пустой ответ наугад."""
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        '  mCurrentFocus=null\n'
        '  mFocusedApp=AppWindowToken{abc token=ActivityRecord{1 u0 com.a.b/.Main t2}}\n'))
    assert adb_app_current() == {'package': 'com.a.b', 'activity': 'com.a.b.Main'}


def test_current_empty_without_focus(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: 'WINDOW MANAGER STATE\nmHoldScreen=NULL\n')
    assert adb_app_current() == {}


# ————— список пакетов —————

def test_list_third_party_sorted_and_filtered(monkeypatch):
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return ('package:com.zeta.app\npackage:com.Alpha.game\n'
                'package:com.zeta.other\nмусорная строка без двоеточия')
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    assert adb_app_list() == ['com.Alpha.game', 'com.zeta.app', 'com.zeta.other']
    assert '-3' in seen[0], 'по умолчанию только пользовательские пакеты'


def test_list_query_case_insensitive(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        'package:org.telegram.messenger\npackage:com.whatsapp\n'))
    assert adb_app_list(query='TELEGRAM') == ['org.telegram.messenger']


def test_list_system_keeps_platform_packages(monkeypatch):
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return 'package:com.android.settings\n'
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    assert adb_app_list(system=True) == ['com.android.settings']
    assert '-3' not in seen[0]


# ————— запуск —————

def test_start_with_activity_uses_am_component(monkeypatch):
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return 'Starting: Intent { cmp=com.example.app/.Main }\n'
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    assert adb_app_start('com.example.app', activity='.Main') == 'com.example.app/.Main'
    assert seen[0] == ('shell', 'am', 'start', '-n', 'com.example.app/.Main')


def test_start_default_uses_monkey_launcher(monkeypatch):
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return '  bash arg: -p\nEvents injected: 1\n'
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    assert adb_app_start('com.example.app') == 'com.example.app'
    assert seen[0][1:] == ('monkey', '-p', 'com.example.app',
                           '-c', 'android.intent.category.LAUNCHER', '1')


@pytest.mark.parametrize('out', [
    'Error: Activity class {com.x/com.x.Main} does not exist.\n',
    'Error: No activities found to run, monkey aborted.\n',
    'Exception occurred while executing...\n',
])
def test_start_failure_with_zero_code_detected(monkeypatch, out):
    """И `am`, и `monkey` о провале сообщают нулевым кодом — верить коду тут нельзя."""
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: out)
    with pytest.raises(RuntimeError, match='запуск'):
        adb_app_start('com.x', activity='.Main')


def test_stop_sends_force_stop(monkeypatch):
    seen = []
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: seen.append(a) or '')
    adb_app_stop('com.example.app')
    assert seen[0] == ('shell', 'am', 'force-stop', 'com.example.app')


# ————— сброс данных —————

def test_clear_refuses_without_confirm(monkeypatch):
    """Без confirm случайный вызов не должен дотронуться до телефона вообще."""
    calls = []
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError, match='confirm=True'):
        adb_app_clear('com.example.app')
    assert calls == []


def test_clear_requires_success(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: 'Error: not found\n')
    with pytest.raises(RuntimeError, match='Success'):
        adb_app_clear('com.example.app', confirm=True)


def test_clear_returns_output_on_success(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: 'Success\n')
    assert adb_app_clear('com.example.app', confirm=True) == 'Success\n'


# ————— ожидание переднего плана —————

class _Clock:
    """Часы и пауза заодно: sleep двигает monotonic, тесты идут без реальных секунд."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def patch(self, monkeypatch):
        monkeypatch.setattr(time, 'monotonic', self.monotonic)
        monkeypatch.setattr(time, 'sleep', self.sleep)


def test_wait_returns_when_app_reaches_foreground(monkeypatch):
    clock = _Clock()
    clock.patch(monkeypatch)
    polls = [{'package': 'launcher', 'activity': 'L'},
             {'package': 'launcher', 'activity': 'L'},
             {'package': 'com.example.app', 'activity': 'com.example.app.Main'}]
    monkeypatch.setattr(app_mod, 'adb_app_current', lambda **k: polls.pop(0))
    found = adb_app_wait('com.example.app', timeout=10)
    assert found['package'] == 'com.example.app'


def test_wait_timeout_names_what_is_foreground(monkeypatch):
    clock = _Clock()
    clock.patch(monkeypatch)
    monkeypatch.setattr(app_mod, 'adb_app_current',
                        lambda **k: {'package': 'com.other', 'activity': 'X'})
    with pytest.raises(TimeoutError, match='сейчас com.other'):
        adb_app_wait('com.example.app', timeout=2)


def test_wait_timeout_says_no_focus_when_screen_dark(monkeypatch):
    clock = _Clock()
    clock.patch(monkeypatch)
    monkeypatch.setattr(app_mod, 'adb_app_current', lambda **k: {})
    with pytest.raises(TimeoutError, match='фокуса нет'):
        adb_app_wait('com.example.app', timeout=1)


# ————— версия —————

def test_version_parses_dumpsys_fields(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        'Package [com.example.app] (a1b2):\n'
        '    versionCode=45 minSdk=24 targetSdk=34\n'
        '    versionName=1.2.3\n'
        '    firstInstallTime=2026-11-01 10:20:30\n'
        '    lastUpdateTime=2026-12-01 08:00:00\n'))
    assert adb_app_version('com.example.app') == {
        'package': 'com.example.app', 'version': '1.2.3', 'code': '45',
        'installed': '2026-11-01 10:20:30', 'updated': '2026-12-01 08:00:00'}


def test_version_unknown_package_raises(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: '')
    with pytest.raises(RuntimeError, match='не найден'):
        adb_app_version('com.nope.app')


# ————— установка —————

def test_install_missing_file_is_value_error(tmp_path):
    with pytest.raises(ValueError, match='не найден'):
        adb_app_install(str(tmp_path / 'absent.apk'))


def test_install_passes_reinstall_and_downgrade_flags(tmp_path, monkeypatch):
    apk = tmp_path / 'app.apk'
    apk.write_bytes(b'APK')
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return 'Performing Streamed Install\nSuccess\n'
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    assert 'Success' in adb_app_install(str(apk), downgrade=True)
    assert list(seen[0]) == ['install', '-r', '-t', '-d', str(apk)]


def test_install_failure_in_stdout_expands_to_hint(tmp_path, monkeypatch):
    """`adb install` пишет Failure и в stdout с нулевым кодом — подсказка обязательна."""
    apk = tmp_path / 'app.apk'
    apk.write_bytes(b'APK')
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        'Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: '
        'Package com.x signatures do not match the previously installed version]'))
    with pytest.raises(RuntimeError, match='adb uninstall'):
        adb_app_install(str(apk))


def test_install_downgrade_hint_from_exception(tmp_path, monkeypatch):
    apk = tmp_path / 'app.apk'
    apk.write_bytes(b'APK')

    def boom(*args, **k):
        raise RuntimeError('adb install -r: Failure [INSTALL_FAILED_VERSION_DOWNGRADE: '
                           'Downgrade detected]')
    monkeypatch.setattr(app_mod, 'adb_run', boom)
    with pytest.raises(RuntimeError, match='downgrade=True'):
        adb_app_install(str(apk))


def test_install_plain_failure_keeps_text(tmp_path, monkeypatch):
    apk = tmp_path / 'app.apk'
    apk.write_bytes(b'APK')
    monkeypatch.setattr(app_mod, 'adb_run',
                        lambda *a, **k: 'Failure [INSTALL_FAILED_INVALID_URI]')
    with pytest.raises(RuntimeError, match='INSTALL_FAILED_INVALID_URI'):
        adb_app_install(str(apk))


# ————— снятие APK —————

def test_pull_apk_orders_base_first(tmp_path, monkeypatch):
    seen_args = []
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: (
        'package:/data/app/~~hQ==/com.x-base/base.apk\n'
        'package:/data/app/~~hQ==/com.x-base/split_config.ru.apk\n'
        'package:/data/app/~~hQ==/com.x-base/split_config.arm64.apk\n'))
    monkeypatch.setattr(app_mod, 'adb_file_pull',
                        lambda remote, out_dir, **k: seen_args.append(remote)
                        or str(out_dir) + '/' + remote.rsplit('/', 1)[-1])
    got = adb_app_pull_apk('com.x', str(tmp_path))
    assert [p.rsplit('/', 1)[-1] for p in got] == \
        ['base.apk', 'split_config.arm64.apk', 'split_config.ru.apk']
    assert seen_args[0].endswith('base.apk')


def test_pull_apk_unknown_package_raises(monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_run', lambda *a, **k: 'error: package com.x not found\n')
    with pytest.raises(RuntimeError, match='pm path пуст'):
        adb_app_pull_apk('com.x')


def test_pull_apk_quotes_package_in_shell(monkeypatch):
    seen = []

    def fake_run(*args, **k):
        seen.append(args)
        return 'package:/data/app/base.apk\n'
    monkeypatch.setattr(app_mod, 'adb_run', fake_run)
    monkeypatch.setattr(app_mod, 'adb_file_pull', lambda *a, **k: '/tmp/base.apk')
    adb_app_pull_apk("com.x; rm -rf /")
    assert 'pm path ' + shlex.quote("com.x; rm -rf /") in seen[0][1]
