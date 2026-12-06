"""Тесты `systemd_journal_tail`: сборка выборки, хвост и error-пути — офлайн.

Ни `journalctl`, ни `ssh` не дёргаются: подменены `subprocess.run` и `ssh_x`.
Ценность — в реальной логике: какие флаги едут в argv, как `grep` сужает
хвост после углублённого скана, как таймаут и «journalctl не найден»
превращаются в `code`/`error`, и что `-f` (вечный процесс) не заводится.
"""
import subprocess

import ssh_.ssh_x as ssh_mod
import systemd_.systemd_journal as journal_mod
from systemd_.systemd_journal import SYSTEMD_JOURNAL_SCAN, systemd_journal_tail


def _fake_run(seen, output='', code=0, error=''):
    """journalctl-подделка: отдаёт заданный stdout/stderr, записывает argv."""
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


# ————— чем ограничена выборка —————

def test_neither_unit_nor_pid_answered_without_call(monkeypatch):
    """Не сказано, чей журнал: code -1 со словом, journalctl не запускается вовсе."""
    def never(argv, **kwargs):
        raise AssertionError('journalctl запущен, когда его не просили')

    monkeypatch.setattr(subprocess, 'run', never)
    out = systemd_journal_tail()
    assert out['code'] == -1
    assert 'unit' in out['error'] and 'pid' in out['error']
    assert out['lines'] == []


def test_unit_flag_and_default_tail_in_argv(monkeypatch):
    """Свой хост: argv = journalctl -q -u ЮНИТ -n 50 --no-pager -a — без слежения."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output='x\n'))
    out = systemd_journal_tail('ds-shell.service')
    assert seen[0] == ['journalctl', '-q', '-u', 'ds-shell.service',
                       '-n', '50', '--no-pager', '-a']
    assert out['code'] == 0 and out['lines'] == ['x']


def test_pid_match_replaces_unit_when_name_unknown(monkeypatch):
    """Юнита нет — выборка по полю journald `_PID`, флаг `-u` не участвует."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output='p\n'))
    out = systemd_journal_tail('', pid=4242)
    assert '_PID=4242' in seen[0]
    assert '-u' not in seen[0]
    assert out['code'] == 0


def test_unit_and_pid_filters_combine(monkeypatch):
    """Юнит и pid вместе складываются: строки процесса внутри юнита."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen))
    systemd_journal_tail('cron.service', pid=7)
    argv = seen[0]
    assert argv[argv.index('-u') + 1] == 'cron.service'
    assert '_PID=7' in argv


def test_user_scope_flag_before_match(monkeypatch):
    """`--user`: менеджер пользователя, флаг стоит до совпадений и `-n`."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen))
    systemd_journal_tail('svc.service', user=True)
    argv = seen[0]
    assert argv[1] == '--user' and argv[0] == 'journalctl'


def test_since_goes_to_local_argv_unquoted(monkeypatch):
    """`since` доезжает парой `--since <значение>` — в argv кавычки не нужны."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen))
    systemd_journal_tail('svc.service', since='1 hour ago')
    argv = seen[0]
    assert argv[argv.index('--since') + 1:] == ['1 hour ago']


def test_tail_never_below_one_line(monkeypatch):
    """`lines=0` не обязан означать «всё»: в `-n` всё равно встанет минимум 1."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output='a\nb\n'))
    out = systemd_journal_tail('svc.service', lines=0)
    argv = seen[0]
    assert argv[argv.index('-n') + 1] == '1'
    assert out['lines'] == ['b']


def test_follow_flag_never_present(monkeypatch):
    """Никакого `-f`: процесс слежения не завершается и висел бы до таймаута."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output='a\n'))
    systemd_journal_tail('svc.service')
    assert '-f' not in seen[0] and '--follow' not in seen[0]


# ————— фильтр и хвост на нашей стороне —————

def test_grep_scans_deep_and_filters_case_insensitively(monkeypatch):
    """С фильтром journalctl тащится широко, остаются только строки с подстрокой."""
    seen = []
    raw = 'ERR boot\nquiet\nErr again\nquiet too\n'
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output=raw))
    out = systemd_journal_tail('svc.service', grep='err')
    assert out['lines'] == ['ERR boot', 'Err again']
    argv = seen[0]
    assert argv[argv.index('-n') + 1] == str(SYSTEMD_JOURNAL_SCAN)


def test_grep_tail_counts_after_filter(monkeypatch):
    """`lines` при grep — сколько строк ПОСЛЕ фильтра, а не последних вообще."""
    seen = []
    raw = 'a\nERROR x\nb\nERROR y\nc\n'
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output=raw))
    out = systemd_journal_tail('svc.service', grep='error', lines=1)
    assert out['lines'] == ['ERROR y']


def test_empty_journal_is_clean_zero_not_error(monkeypatch):
    """Пустой вывод при code 0 — журнал действительно чист, error пуст."""
    seen = []
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output=''))
    out = systemd_journal_tail('svc.service')
    assert out == {'code': 0, 'lines': [], 'error': ''}


def test_nonzero_exit_keeps_code_and_error(monkeypatch):
    """Не пустили (нет группы `adm`): rc и stderr доезжают вызывающему как есть."""
    seen = []
    err = 'Permission denied reading journal'
    monkeypatch.setattr(subprocess, 'run', _fake_run(seen, output='', code=1, error=err))
    out = systemd_journal_tail('other.service')
    assert out['code'] == 1 and out['error'] == err and out['lines'] == []


def test_journalctl_missing_is_named(monkeypatch):
    """Машина без systemd: `journalctl не найден`, а не traceback."""
    def missing(argv, **kwargs):
        raise FileNotFoundError('journalctl')

    monkeypatch.setattr(subprocess, 'run', missing)
    out = systemd_journal_tail('svc.service')
    assert out['code'] == -1 and 'не найден' in out['error']
    assert out['lines'] == []


def test_journalctl_hang_returns_timeout_error(monkeypatch):
    """Потолок истёк: code -1 и секунды названы в error, без следа hang'а."""
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, timeout=7.5)

    monkeypatch.setattr(subprocess, 'run', hang)
    out = systemd_journal_tail('svc.service', timeout=7.5)
    assert out['code'] == -1
    assert '7.5' in out['error'] and out['lines'] == []


# ————— поход на ферму —————

def test_remote_script_carries_same_flags(monkeypatch):
    """С хоста фермы — тот же набор флагов одной строкой; `-f` по-прежнему нет."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen, output='r1\nr2\n'))
    out = systemd_journal_tail('svc.service', host='gx10-2', user=True)
    [host, script, kwargs] = seen[0]
    assert host == 'gx10-2' and kwargs['timeout']
    assert script.startswith('journalctl --user -q -u svc.service -n 50 --no-pager -a')
    assert '-f' not in script.split()
    assert out['lines'] == ['r1', 'r2']


def test_remote_since_is_quoted(monkeypatch):
    """`since` в походной строке экранируется: пробелы не режут аргумент."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen))
    systemd_journal_tail('svc.service', host='gx10-2', since='1 hour ago')
    assert "--since '1 hour ago'" in seen[0][1]


def test_remote_pid_match_without_unit(monkeypatch):
    """На ферме тоже годится выборка по pid: `_PID` в скрипте, `-u` нет."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen, output='x\n'))
    out = systemd_journal_tail('', pid=99, host='gx10-2')
    assert '_PID=99' in seen[0][1] and '-u' not in seen[0][1].split()
    assert out['code'] == 0


def test_remote_error_and_code_pass_through(monkeypatch):
    """Ошибка похода (не пустили к журналу) не прячется: code и error как у ssh_x."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x',
                        _fake_ssh(seen, output='', code=1, error='no access'))
    out = systemd_journal_tail('other.service', host='gx10-2')
    assert out['code'] == 1 and out['error'] == 'no access' and out['lines'] == []


def test_remote_null_output_becomes_no_lines(monkeypatch):
    """ssh_x отдаёт output=None (пусто) — это пустой хвост, а не падение."""
    seen = []
    monkeypatch.setattr(ssh_mod, 'ssh_x', _fake_ssh(seen, output=None))
    out = systemd_journal_tail('svc.service', host='gx10-2')
    assert out['lines'] == [] and out['code'] == 0
