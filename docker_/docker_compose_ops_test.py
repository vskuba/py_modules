"""Тесты `docker_compose_ops`: рестарт с подтверждением, журнал с `--since`, фильтр — офлайн.

Docker — это `subprocess.run`, он подменён маршрутизацией по команде; часы цикла
(`time.monotonic`, `time.sleep`) подкручены, чтобы ветки ожидания проходили мгновенно.
Проверяется решение «готов ли сервис», формат штампа `--since`, хвост журнала и то,
что сообщения об отказе не смешиваются со строками журнала.
"""
import itertools
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import docker_.docker_compose_ops as ops


def _ns(returncode=0, stdout='', stderr=''):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _docker(restart=None, cid='cid\n', logs=None, inspect='running'):
    """Маршрутизатор docker-команд: каждый ответ — заготовка, вызовы помнятся."""
    calls = []

    def fake(command, **kw):
        calls.append((command, kw))
        if command[:3] == ['docker', 'compose', 'restart']:
            return restart or _ns()
        if command[:3] == ['docker', 'compose', 'ps']:
            return _ns(stdout=cid)
        if command[:2] == ['docker', 'logs']:
            return logs or _ns(stdout='boot\n')
        if command[1] == 'inspect':
            return _ns(stdout=inspect)
        raise AssertionError(f'неожиданная команда: {command}')
    return fake, calls


def _clock(monkeypatch, first_values=(0.0, 1.0)):
    """monotonic: первые значения по списку, дальше — сразу за любой deadline; сон — пустой."""
    seq = itertools.chain(iter(first_values), itertools.repeat(10 ** 9))
    monkeypatch.setattr(ops.time, 'monotonic', lambda: next(seq))
    monkeypatch.setattr(ops.time, 'sleep', lambda s: None)


# ————— контейнер и журнал —————


def test_ops_container_id_takes_first_line(monkeypatch):
    """`ps -q` мог напечатать несколько id — берётся первый, пробелы обрезаны."""
    fake, calls = _docker(cid='  abc123 \nextra\n')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    assert ops._container_id('svc', '/proj') == 'abc123'
    assert calls[0][0] == ['docker', 'compose', 'ps', '-q', 'svc']
    assert calls[0][1]['cwd'] == '/proj'


def test_ops_logs_since_epoch_becomes_utc_stamp(monkeypatch):
    """epoch-секунда превращается в штамп GMT `...Z` — docker понимает только такой."""
    fake, calls = _docker(logs=_ns(stdout='a\nb\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    lines, err = ops._logs_since('cid', 0, tail=0)
    assert lines == ['a', 'b'] and err == ''
    assert calls[0][0] == ['docker', 'logs', '--since', '1970-01-01T00:00:00Z', 'cid']


def test_ops_logs_since_string_passes_verbatim(monkeypatch):
    """Готовую docker-длительность (`10m`) не переформатировать."""
    fake, calls = _docker()
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    ops._logs_since('cid', '10m', tail=0)
    assert calls[0][0] == ['docker', 'logs', '--since', '10m', 'cid']


def test_ops_logs_since_tail_keeps_last(monkeypatch):
    """tail=N — последние N строк, порядок исходный."""
    fake, _ = _docker(logs=_ns(stdout='1\n2\n3\n4\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    lines, _ = ops._logs_since('cid', '10m', tail=2)
    assert lines == ['3', '4']


def test_ops_logs_refusal_is_not_journal(monkeypatch):
    """Отказ читать (`rc!=0`) — ошибка, а не журнал; штатный stderr в строки не лезет."""
    fake, _ = _docker(logs=_ns(returncode=1, stderr='usage: --no-color unknown'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    assert ops._logs_since('cid', '10m', tail=0) == ([], 'usage: --no-color unknown')

    fake, _ = _docker(logs=_ns(stdout='a\n', stderr='warn\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    assert ops._logs_since('cid', '10m', tail=0) == (['a'], '')


# ————— журнал по регулярке —————


def test_logs_grep_no_container_says_so(monkeypatch):
    fake, _ = _docker(cid='')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_logs_grep('persona_uvicorn')
    assert got == {'lines': [], 'total': 0,
                   'error': 'контейнер сервиса «persona_uvicorn» не найден'}


def test_logs_grep_filters_counts_before_tail(monkeypatch):
    """total — сколько подошло регуляркой, lines — не больше tail последних из них."""
    fake, calls = _docker(logs=_ns(stdout='err a\nok b\nerr c\nok d\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_logs_grep('svc', 'err', tail=1)
    assert got['lines'] == ['err c'] and got['total'] == 2 and got['error'] == ''
    assert calls[0][0] == ['docker', 'compose', 'ps', '-q', 'svc']
    log_call = next(c for c, _ in calls if c[:2] == ['docker', 'logs'])
    assert log_call[2:4] == ['--since', '10m']   # since доходит до docker как строка


def test_logs_grep_blank_pattern_keeps_all(monkeypatch):
    fake, _ = _docker(logs=_ns(stdout='a\nb\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_logs_grep('svc')
    assert got['lines'] == ['a', 'b'] and got['total'] == 2


def test_logs_grep_passes_logs_error(monkeypatch):
    fake, _ = _docker(cid='cid\n', logs=_ns(returncode=1, stderr='no such container'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_logs_grep('svc')
    assert got == {'lines': [], 'total': 0, 'error': 'no such container'}


# ————— рестарт с ожиданием —————


def test_restart_wait_failure_reports_stderr_or_fallback(monkeypatch):
    """Неудачный рестарт: ответ restart-failed со словом из stderr, а при пустом — шаблон."""
    fake, _ = _docker(restart=_ns(returncode=1, stderr='no such service: web\n'))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_restart_wait('web')
    assert got['ok'] is False and got['state'] == 'restart-failed'
    assert got['error'] == 'no such service: web'

    fake, _ = _docker(restart=_ns(returncode=1))
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    assert 'web' in ops.docker_compose_restart_wait('web')['error']


def test_restart_wait_no_container(monkeypatch):
    fake, _ = _docker(cid='')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_restart_wait('svc')
    assert got['ok'] is False and got['state'] == 'no-container'


def test_restart_wait_ready_regex_ends_wait_with_log_tail(monkeypatch):
    """Строка готовности в журнале после рестарта — ok=True, state=ready, хвост не больше 15."""
    log = '\n'.join(f'line {i}' for i in range(20)) + '\nUvicorn running on http://0.0.0.0:8000\n'
    fake, calls = _docker(logs=_ns(stdout=log), inspect='')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_restart_wait('svc', ready='Uvicorn running')
    assert got['ok'] is True and got['state'] == 'ready' and got['error'] == ''
    assert len(got['log']) == 15 and got['log'][-1].startswith('Uvicorn running')
    # inspect не звался: готовность доказана журналом, а статус тут не при чём
    assert not [c for c, _ in calls if c[1] == 'inspect']


def test_restart_wait_journal_is_taken_since_restart(monkeypatch):
    """Журнал берётся с момента рестарта — иначе признак из прошлой жизни даст ok раньше времени."""
    fake, calls = _docker()
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    _clock(monkeypatch)
    ops.docker_compose_restart_wait('svc', ready='Uvicorn running', timeout=5)
    log_call = next(c for c, _ in calls if c[:2] == ['docker', 'logs'])
    stamp = log_call[3]
    assert stamp != '10m' and stamp.endswith('Z')      # не длительность, а штамп момента


def test_restart_wait_status_running_without_ready(monkeypatch):
    """Без регулярки готовности верим статусу: running — это поднялся."""
    fake, _ = _docker(inspect='running\n')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_restart_wait('svc')
    assert got['ok'] is True and got['state'] == 'running'


def test_restart_wait_exited_is_failure(monkeypatch):
    """После рестарта контейнер упал — ok=False и прямое слово про падение."""
    fake, _ = _docker(inspect='exited\n')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    got = ops.docker_compose_restart_wait('svc')
    assert got['ok'] is False and got['state'] == 'exited' and 'упал' in got['error']


def test_restart_wait_timeout_with_ready_keeps_last_state(monkeypatch):
    """Потолок с регуляркой: ok=False, state — последний увиденный статус, в error — сама регулярка."""
    fake, _ = _docker(logs=_ns(stdout='boot\n'), inspect='restarting\n')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    _clock(monkeypatch)
    got = ops.docker_compose_restart_wait('svc', ready='Uvicorn running', timeout=5)
    assert got['ok'] is False and got['state'] == 'restarting'
    assert 'не сказал' in got['error'] and 'Uvicorn running' in got['error']


def test_restart_wait_timeout_without_ready_says_not_up(monkeypatch):
    """Потолок без регулярки и без внятного статуса: state=waiting, честное «не поднялся»."""
    fake, _ = _docker(inspect='')
    monkeypatch.setattr(ops.subprocess, 'run', fake)
    _clock(monkeypatch)
    got = ops.docker_compose_restart_wait('svc', timeout=5)
    assert got['ok'] is False and got['state'] == 'waiting'
    assert 'не поднялся' in got['error']


@pytest.mark.xfail(strict=True, reason='BUG: TimeoutExpired из `docker compose restart` '
                                       'не перехвачен и разит вызывающего вопреки '
                                       'докстрингу «ok=False — не исключение»')
def test_restart_wait_restart_timeout_is_answer_not_exception(monkeypatch):
    """Докстринг обещает таймаут ответом; висящая команда restart кидает наружу."""
    def boom(command, **kw):
        raise subprocess.TimeoutExpired(command, 90)
    monkeypatch.setattr(ops.subprocess, 'run', boom)
    got = ops.docker_compose_restart_wait('svc', timeout=90)
    assert got['ok'] is False and 'svc' in got['error']


# ————— CLI —————


def test_cli_logs_prints_filtered_lines(monkeypatch, capsys):
    """`logs svc --grep err`: подошедшие строки — в stdout, выход без кода."""
    fake, _ = _docker(cid='cid\n', logs=_ns(stdout='err a\nok b\nerr c\n'))
    sys.modules.pop('docker_.docker_compose_ops', None)
    monkeypatch.setattr(subprocess, 'run', fake)
    monkeypatch.setattr(sys, 'argv', ['ops', 'logs', 'svc', '--grep', 'err'])
    runpy.run_module('docker_.docker_compose_ops', run_name='__main__')
    assert capsys.readouterr().out == 'err a\nerr c\n'


def test_cli_logs_missing_container_exits_one(monkeypatch, capsys):
    """Сервиса нет — слово в stderr и код 1, а не пустой молчаливый вывод."""
    fake, _ = _docker(cid='')
    sys.modules.pop('docker_.docker_compose_ops', None)
    monkeypatch.setattr(subprocess, 'run', fake)
    monkeypatch.setattr(sys, 'argv', ['ops', 'logs', 'ghost'])
    with pytest.raises(SystemExit) as ex:
        runpy.run_module('docker_.docker_compose_ops', run_name='__main__')
    assert ex.value.code == 1
    assert 'ghost' in capsys.readouterr().err
