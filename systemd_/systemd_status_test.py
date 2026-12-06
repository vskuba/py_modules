"""Тесты `systemd_status_get`: разбор `systemctl show` и поля ответа — офлайн.

`systemctl` и `ssh_x` подменены; проверяется настоящая логика: разбор формата
`Ключ=значение` (с `=` внутри значения), числовые поля, «память не учитывается»
как `None`, состояние несуществующего юнита и error-пути.
"""
import subprocess

import ssh_.ssh_x as ssh_mod
import systemd_.systemd_status as mod
from systemd_.systemd_status import SYSTEMD_MEMORY_UNSET, SYSTEMD_STATUS_PROPS


def _fake_run(seen, output='', code=0, error=''):
    """systemctl-подделка: отдаёт заданный stdout, записывает argv."""
    def fake(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, code, output, error)
    return fake


def _fake_ssh(seen, output='', code=0, error=''):
    """Поход на ферму: скрипт записывается, ответ — заданный словарь."""
    def fake(host, script, **kwargs):
        seen.append((host, script, kwargs))
        return {'code': code, 'output': output, 'error': error}
    return fake


# ————— разбор машинного формата —————

def test_parse_keeps_equals_inside_value():
    """Значение с собственной `=` (описание юнита) не режется пополам."""
    fields = mod._parse('Description=DS shell = daemon\nActiveState=active\n')
    assert fields['Description'] == 'DS shell = daemon'
    assert fields['ActiveState'] == 'active'


def test_parse_skips_junk_and_strips():
    """Строки без `=` в стороне, пробельные хвосты сняты, пусто — пустой словарь."""
    assert mod._parse('ActiveState= active \nNoEquals\n\n') == {'ActiveState': 'active'}
    assert mod._parse('') == {} and mod._parse(None) == {}


def test_number_garbage_becomes_zero():
    """Числовое поле без значения или с мусором — 0, а не исключение."""
    assert mod._number('42') == 42
    assert mod._number(None) == 0 and mod._number('') == 0
    assert mod._number('n/a') == 0


def test_memory_unset_sentinel_is_none_not_huge():
    """`-1` беззнаковым числом — «память не учитывается», то есть None."""
    assert mod._memory(str(SYSTEMD_MEMORY_UNSET)) is None
    assert mod._memory('0') is None and mod._memory(None) is None
    assert mod._memory('1048576') == 1048576


# ————— поля ответа из локального show —————

def test_local_argv_lists_every_property(monkeypatch):
    """В argv — `systemctl show ЮНИТ` и по `--property=` на каждое поле опроса."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen))
    mod.systemd_status_get('ds-shell.service')
    argv = seen[0]
    assert argv[:3] == ['systemctl', 'show', 'ds-shell.service']
    assert argv[3:] == [f'--property={p}' for p in SYSTEMD_STATUS_PROPS]


def test_user_scope_flag_before_show(monkeypatch):
    """`--user` — менеджер пользователя: флаг стоит до `show`."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen))
    mod.systemd_status_get('svc.service', user=True)
    assert seen[0][:3] == ['systemctl', '--user', 'show']


def test_fields_map_from_show_output(monkeypatch):
    """Полный вывод show: state/sub/enabled/pid/restarts и память байтами."""
    raw = ('ActiveState=active\nSubState=running\nUnitFileState=enabled\n'
           'MainPID=4242\nMemoryCurrent=1048576\nNRestarts=7\n'
           'Description=DS shell = daemon\n')
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen, output=raw))
    out = mod.systemd_status_get('ds-shell.service')
    assert out['code'] == 0 and out['error'] == ''
    assert (out['state'], out['sub'], out['enabled']) == ('active', 'running', 'enabled')
    assert out['pid'] == 4242 and out['memory'] == 1048576
    assert out['restarts'] == 7 and out['description'] == 'DS shell = daemon'


def test_memory_outside_accounting_is_none(monkeypatch):
    """GB10-норма: MemoryCurrent без значения — `memory: None`, не ноль и не гигантище."""
    raw = f'ActiveState=active\nMainPID=5\nMemoryCurrent={SYSTEMD_MEMORY_UNSET}\n'
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen, output=raw))
    assert mod.systemd_status_get('svc.service')['memory'] is None


def test_restart_counter_visible_while_state_lies(monkeypatch):
    """«Активный» юнит, рестартующий каждую минуту, виден по restarts."""
    raw = 'ActiveState=active\nSubState=running\nNRestarts=23\n'
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen, output=raw))
    out = mod.systemd_status_get('looping.service')
    assert out['state'] == 'active' and out['restarts'] == 23


def test_unknown_unit_state_is_unknown(monkeypatch):
    """Юнита нет — вывод пуст: state `unknown`, pid 0, память None, restarts 0."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fake_run(seen, output=''))
    out = mod.systemd_status_get('nope.service')
    assert out['state'] == 'unknown' and out['sub'] == 'unknown'
    assert out['pid'] == 0 and out['memory'] is None and out['restarts'] == 0
    assert out['enabled'] == '' and out['description'] == ''


def test_systemctl_missing_is_named(monkeypatch):
    """Машина без systemd: `systemctl не найден`, а не traceback."""
    def missing(argv, **kwargs):
        raise FileNotFoundError('systemctl')

    monkeypatch.setattr(mod.subprocess, 'run', missing)
    out = mod.systemd_status_get('svc.service')
    assert out['code'] == -1 and 'не найден' in out['error']
    assert out['state'] == 'unknown'


def test_systemctl_hang_returns_timeout_error(monkeypatch):
    """Потолок истёк: code -1 и секунды названы в error."""
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, timeout=7.5)

    monkeypatch.setattr(mod.subprocess, 'run', hang)
    out = mod.systemd_status_get('svc.service', timeout=7.5)
    assert out['code'] == -1 and '7.5' in out['error']
    assert out['state'] == 'unknown'


def test_nonzero_exit_keeps_code_and_error(monkeypatch):
    """rc и stderr доезжают как есть — пустота ≠ «юнит жив»."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run',
                        _fake_run(seen, output='', code=1, error='Failed to show property'))
    out = mod.systemd_status_get('ghost.service')
    assert out['code'] == 1 and out['error'] == 'Failed to show property'


# ————— поход на ферму —————

def test_remote_script_shows_props_with_instance_name(monkeypatch):
    """На ферме — тот же show одной строкой; экземпляр с собачкой доезжает как есть."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen, output='ActiveState=active\n'))
    out = mod.systemd_status_get('ds-shell@home.service', host='gx10-2')
    [host, script, kwargs] = seen[0]
    assert host == 'gx10-2' and kwargs['timeout']
    assert script.startswith('systemctl show ds-shell@home.service ')
    assert '--property=NRestarts' in script and '--property=MemoryCurrent' in script
    assert out['state'] == 'active' and out['code'] == 0


def test_remote_user_flag_before_show(monkeypatch):
    """Пользовательский юнит на ферме: `--user` до `show`."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen))
    mod.systemd_status_get('svc.service', host='gx10-2', user=True)
    assert seen[0][1].startswith('systemctl --user show svc.service ')


def test_remote_error_passes_through(monkeypatch):
    """Ошибка похода не прячется: code и error как у ssh_x, state — unknown."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x',
                        _fake_ssh(seen, output='', code=255, error='ssh: connect failed'))
    out = mod.systemd_status_get('svc.service', host='gx10-2')
    assert out['code'] == 255 and out['error'] == 'ssh: connect failed'
    assert out['state'] == 'unknown'
