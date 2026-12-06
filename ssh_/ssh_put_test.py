"""Тесты `ssh_put`: argv переноса rsync/scp, права, таймауты — офлайн, `subprocess.run` и `ssh_x` подменены."""
import shlex
import subprocess

import pytest

import ssh_.ssh_x
from ssh_ import ssh_put as mod


# ————— перенос: argv и форма ответа —————

def test_rsync_argv_and_stripped_answer(monkeypatch):
    """Перенос — `rsync -a -- src host:dest`; вывод стрипнут, таймаут уехал в subprocess."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(seen, stdout=' ok \n', stderr='\n'))

    got = mod.ssh_put('/tmp/a', 'vskuba@gx10-2', '/srv/a.sh')

    assert got == {'code': 0, 'output': 'ok', 'error': ''}
    [(argv, kw)] = seen
    assert argv == ['rsync', '-a', '--', '/tmp/a', 'vskuba@gx10-2:/srv/a.sh']
    assert kw['timeout'] == mod.SSH_PUT_TIMEOUT


def test_rsync_failure_returned_as_is_without_chmod(monkeypatch):
    """Сорванный перенос — ответ rsync целиком; права за ним не гонятся."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(seen, rc=23, stderr='rsync: denied'))
    monkeypatch.setattr(ssh_.ssh_x, 'ssh_x', _never('chmod при мёртвом переносе'))

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', mode='0755')

    assert got == {'code': 23, 'output': '', 'error': 'rsync: denied'}


# ————— fallback и отказ транспорта —————

def test_scp_fallback_when_no_rsync(monkeypatch):
    """Нет `rsync` — тот же перенос уходит `scp`-ом с теми же аргументами."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fallback_scp(seen))

    got = mod.ssh_put('/tmp/a', 'vskuba@gx10-2', '/srv/a.sh')

    assert got['code'] == 0
    [(first, _), (second, _)] = seen
    assert first[0] == 'rsync' and second[0] == 'scp'
    assert second == ['scp', '--', '/tmp/a', 'vskuba@gx10-2:/srv/a.sh']


def test_neither_rsync_nor_scp_is_record(monkeypatch):
    """Ни одного переносчика в PATH — запись `code=-1` с внятным словом, не исключение."""
    def run(argv, **kw):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(mod.subprocess, 'run', run)

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh')

    assert got['code'] == -1 and got['output'] == ''
    assert 'rsync' in got['error'] and 'scp' in got['error']


def test_rsync_timeout_is_code_minus_one(monkeypatch):
    """`rsync` не вписался в потолок — `code=-1` и слово про таймаут в `error`."""
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get('timeout'))

    monkeypatch.setattr(mod.subprocess, 'run', run)

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', timeout=5)

    assert got['code'] == -1 and got['output'] == ''
    assert 'rsync' in got['error'] and '5' in got['error']


def test_scp_timeout_is_code_minus_one(monkeypatch):
    """Таймаут уже на `scp`-ветке — та же форма `code=-1`."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _fallback_timeout(seen))

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', timeout=7)

    assert got['code'] == -1 and 'scp' in got['error'] and '7' in got['error']


# ————— права —————

def test_mode_sets_permissions_in_separate_pass_and_move_answer_wins(monkeypatch):
    """Права — отдельный поход `chmod` с закавыченным путём; при успехе ответ — про перенос."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(seen))
    calls = []

    def fake_ssh_x(target, script, **kw):
        calls.append((target, script, kw))
        return {'code': 0, 'output': '', 'error': ''}

    monkeypatch.setattr(ssh_.ssh_x, 'ssh_x', fake_ssh_x)
    dest = '/srv/a script.sh'

    got = mod.ssh_put('/tmp/a', 'vskuba@gx10-2', dest, mode='0755', timeout=42)

    assert got['code'] == 0 and seen                      # ответ — перенос, не chmod
    [(target, script, kw)] = calls
    assert target == 'vskuba@gx10-2'
    assert script == f'chmod 0755 {shlex.quote(dest)}'   # путь с пробелом закавычен
    assert kw['timeout'] == 42


def test_chmod_failure_overshadows_move(monkeypatch):
    """Перенёс, но права выставить не смог — ответ про несостоявшиеся права."""
    monkeypatch.setattr(mod.subprocess, 'run', _recorder([]))
    monkeypatch.setattr(ssh_.ssh_x, 'ssh_x', lambda *a, **kw:
                        {'code': 1, 'output': '', 'error': 'chmod: Operation not permitted'})

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', mode='644')

    assert got == {'code': 1, 'output': '', 'error': 'chmod: Operation not permitted'}


def test_no_mode_means_no_chmod_pass(monkeypatch):
    """Права не просили — второго похода нет."""
    monkeypatch.setattr(mod.subprocess, 'run', _recorder([]))
    monkeypatch.setattr(ssh_.ssh_x, 'ssh_x', _never('chmod без запрошенных прав'))

    got = mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh')

    assert got['code'] == 0


def test_bad_mode_rejected_before_transfer(monkeypatch):
    """Формат прав — `644`/`0755`; мусор — `ValueError` до всякого переноса."""
    calls = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(calls))
    monkeypatch.setattr(ssh_.ssh_x, 'ssh_x', lambda *a, **kw:
                        {'code': 0, 'output': '', 'error': ''})

    for mode in ('888', '77', 'rwx', '0x1ff', '755 '):
        with pytest.raises(ValueError):
            mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', mode=mode)
    assert calls == []

    for mode in ('644', '0755', '755', '0644'):
        mod.ssh_put('/tmp/a', 'gx10-2', '/srv/a.sh', mode=mode)   # формат принимается
    assert len(calls) == 4


def test_two_hosts_in_target_rejected(monkeypatch):
    """Два хоста в цели — `ValueError`, и снова до переноса."""
    calls = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(calls))

    with pytest.raises(ValueError):
        mod.ssh_put('/tmp/a', 'gx10-2 gx10-4', '/srv/a.sh')
    assert calls == []


@pytest.mark.xfail(strict=True, reason='BUG: `_target_split` считает значение флага вторым хостом: '
                                       'цель с ключом из докстринга (`-i ~/.ssh/k user@host`) '
                                       'отвергается ValueError, хотя именно её обещает документация '
                                       'и принимает `ssh_x`')
def test_target_with_key_flag_is_not_rejected(monkeypatch):
    """`ssh_x` ходит по цели `-i ключ хост`; `ssh_put` обязан переносить по той же цели."""
    seen = []
    monkeypatch.setattr(mod.subprocess, 'run', _recorder(seen))

    got = mod.ssh_put('/tmp/a', '-i ~/.ssh/id vskuba@gx10-2', '/srv/a.sh')

    assert got['code'] == 0 and seen[0][0][0] == 'rsync'


# ————— подставные —————

def _recorder(seen, rc=0, stdout='', stderr=''):
    """`subprocess.run`-подделка: пишет argv и kwargs в `seen`, возвращает готовый процесс."""
    def run(argv, **kw):
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, rc, stdout, stderr)
    return run


def _fallback_scp(seen):
    """Первый вызов — `rsync` отсутствует, дальше всё уходит в `scp`."""
    def run(argv, **kw):
        seen.append((argv, kw))
        if argv[0] == 'rsync':
            raise FileNotFoundError('rsync')
        return subprocess.CompletedProcess(argv, 0, '', '')
    return run


def _fallback_timeout(seen):
    """`rsync` отсутствует, `scp` не вписывается в таймаут."""
    def run(argv, **kw):
        seen.append((argv, kw))
        if argv[0] == 'rsync':
            raise FileNotFoundError('rsync')
        raise subprocess.TimeoutExpired(argv, kw.get('timeout'))
    return run


def _never(why):
    """`ssh_x`, чей вызов — провал теста: туда ходить было не нужно."""
    def boom(*a, **kw):
        raise AssertionError(f'лишний поход: {why}')
    return boom
