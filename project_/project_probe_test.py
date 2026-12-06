"""`project_probe_test`: docker и интерпретатор — подставки; проверяется подмена адресов и обёртка.

Живой docker здесь не нужен: окружение контейнера приезжает строками из
подставленного `subprocess`, а проверяется доменная логика — разбор `compose ps`
(обе формы `Names`), замена имён сервисов на `127.0.0.1`, внутренних портов на
опубликованные (включая голый `MYSQL_PORT`), `PYTHONPATH` контейнера наружу не
уезжает, код с `await` оборачивается сам, чужой код возврата — `RuntimeError`
с хвостом stderr.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

import project_.project_probe as pp

SERVICES = [
    {'Service': 'mysql', 'Names': ['app-mysql-1'],
     'Publishers': [{'TargetPort': 3306, 'PublishedPort': 3321}]},
    {'Service': 'redis', 'Names': ['app-redis-1'],
     'Publishers': [{'TargetPort': 6379, 'PublishedPort': 6380}]},
    {'Service': 'uvicorn', 'Names': [{'Name': 'app-uvicorn-1'}],   # новая форма Names
     'Publishers': [{'TargetPort': 8000, 'PublishedPort': 8013}]},
]
CONTAINER_ENV = ['MYSQL_HOST=mysql', 'MYSQL_PORT=3306',
                 'REDIS_URL=queue://redis:6379/0', 'API_PORT=8000',
                 'DATABASE_URL=postgresql://u:p@postgres:5432/db',
                 'PYTHONPATH=/app:/app/py_modules', 'PATH=/usr/local/bin']


def _fake_docker(monkeypatch, rows=SERVICES, containers='app-uvicorn-1\n',
                 env_rows=CONTAINER_ENV, compose_rc=0, garbage=False):
    """Все `docker`-вызовы — в `calls`; на незнакомый docker — громкая ошибка."""
    calls = []

    def run(argv, *args, **kwargs):
        argv = [str(item) for item in argv]
        calls.append((argv, kwargs))
        if argv[:3] == ['docker', 'compose', 'ps']:
            text = '\n'.join(json.dumps(row) for row in rows)
            if garbage:
                text = 'не json\n' + text      # заголовок/шум в NDJSON-потоке
            return subprocess.CompletedProcess(argv, compose_rc, text, '')
        if argv[:2] == ['docker', 'ps']:
            return subprocess.CompletedProcess(argv, 0, containers, '')
        if argv[:2] == ['docker', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, json.dumps(env_rows), '')
        raise AssertionError(f'незнакомый вызов: {argv}')

    monkeypatch.setattr(pp.subprocess, 'run', run)
    return calls


# ————— project_probe_env: разбор и подмена адресов —————

def test_service_names_and_ports_become_host_addresses(tmp_path, monkeypatch):
    calls = _fake_docker(monkeypatch)
    env = pp.project_probe_env('uvicorn', root=tmp_path)
    assert env['MYSQL_HOST'] == '127.0.0.1'                   # имя сервиса → петля
    assert env['MYSQL_PORT'] == '3321'                        # голый внутренний порт
    assert env['REDIS_URL'] == 'queue://127.0.0.1:6380/0'    # хост и порт в URL
    assert env['API_PORT'] == '8013'                          # порт другого сервиса
    assert env['DATABASE_URL'] == CONTAINER_ENV[4].split('=', 1)[1]   # чужие хосты не тронуты
    assert any(kwargs.get('cwd') == str(tmp_path)             # compose — из корня проекта
               for argv, kwargs in calls if argv[:3] == ['docker', 'compose', 'ps'])


def test_container_pythonpath_does_not_leak_out(tmp_path, monkeypatch):
    """`PYTHONPATH` контейнера дочернему не отдаётся, host-овский — остаётся."""
    _fake_docker(monkeypatch)
    env = pp.project_probe_env('uvicorn', root=tmp_path)
    assert '/app' not in env.get('PYTHONPATH', '')
    assert env.get('PYTHONPATH', '') == os.environ.get('PYTHONPATH', '')
    assert env['PATH'] == '/usr/local/bin'                    # остальное — из контейнера


def test_garbage_line_in_compose_ps_is_skipped(tmp_path, monkeypatch):
    """Мусорная строка в NDJSON-выводе `compose ps` не ломает разбор."""
    _fake_docker(monkeypatch, garbage=True)
    assert pp.project_probe_env('uvicorn', root=tmp_path)['MYSQL_HOST'] == '127.0.0.1'


@pytest.mark.xfail(strict=True, reason='BUG: имена сервисов меняются подстрокой без '
                                       'границ слова — URL вида redis://redis:6379 теряет '
                                       'схему, адрес с хоста нерабочий')
def test_service_name_inside_the_scheme_stays_whole(tmp_path, monkeypatch):
    _fake_docker(monkeypatch, env_rows=['REDIS_URL=redis://redis:6379/0'])
    env = pp.project_probe_env('uvicorn', root=tmp_path)
    assert env['REDIS_URL'] == 'redis://127.0.0.1:6380/0'


def test_compose_silence_is_explained(tmp_path, monkeypatch):
    _fake_docker(monkeypatch, compose_rc=1)
    with pytest.raises(RuntimeError, match='compose не ответил'):
        pp.project_probe_env('uvicorn', root=tmp_path)


def test_service_not_running_is_explained(tmp_path, monkeypatch):
    _fake_docker(monkeypatch, rows=SERVICES[:2], containers='app-uvicorn-9\n')
    with pytest.raises(RuntimeError, match='не поднят'):
        pp.project_probe_env('uvicorn', root=tmp_path)


# ————— project_probe: обёртка, окружение, чужой код возврата —————

def _scene(tmp_path, monkeypatch, out='ok\n', rc=0, err=''):
    """Двойник и для docker, и для запуска python; возврат — записи вызовов python."""
    calls = []
    python = tmp_path / '.venv' / 'bin' / 'python'
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text('#!/bin/sh\n', encoding='utf-8')

    def run(argv, *args, **kwargs):
        argv = [str(item) for item in argv]
        if argv[0] == str(python):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, rc, out, err)
        if argv[:3] == ['docker', 'compose', 'ps']:
            return subprocess.CompletedProcess(argv, 0,
                                               '\n'.join(json.dumps(r) for r in SERVICES), '')
        if argv[:2] == ['docker', 'ps']:
            return subprocess.CompletedProcess(argv, 0, 'app-uvicorn-1\n', '')
        if argv[:2] == ['docker', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, json.dumps(['MYSQL_HOST=mysql']), '')
        raise AssertionError(f'незнакомый вызов: {argv}')

    monkeypatch.setattr(pp.subprocess, 'run', run)
    return calls, python


def test_probe_wraps_code_with_await(tmp_path, monkeypatch):
    calls, _ = _scene(tmp_path, monkeypatch)
    assert pp.project_probe('x = await f()\nprint(x)', root=tmp_path) == 'ok\n'
    argv, kwargs = calls[0]
    assert argv[1:3] == ['-u', '-c']
    source = argv[3]
    assert 'async def _main():\n    x = await f()' in source
    assert 'asyncio.run(_main())' in source
    assert kwargs['cwd'] == str(tmp_path)


def test_probe_plain_code_goes_as_is(tmp_path, monkeypatch):
    calls, _ = _scene(tmp_path, monkeypatch)
    pp.project_probe('print(1)', root=tmp_path)
    assert calls[0][0][3] == 'print(1)'


def test_probe_async_flag_false_beats_await_word(tmp_path, monkeypatch):
    calls, _ = _scene(tmp_path, monkeypatch)
    pp.project_probe('await x', root=tmp_path, is_async=False)
    assert calls[0][0][3] == 'await x'


def test_probe_sets_pythonpath_of_the_project(tmp_path, monkeypatch):
    calls, _ = _scene(tmp_path, monkeypatch)
    pp.project_probe('print(1)', root=tmp_path)
    env = calls[0][1]['env']
    assert env['PYTHONPATH'] == os.pathsep.join(
        [str(tmp_path), str(tmp_path / 'py_modules')])
    assert env['MYSQL_HOST'] == '127.0.0.1'                   # окружение панели — с хоста


def test_probe_failure_raises_with_stderr_tail(tmp_path, monkeypatch):
    calls, _ = _scene(tmp_path, monkeypatch, rc=2, err='X' * 2000)
    with pytest.raises(RuntimeError) as err:
        pp.project_probe('boom()', root=tmp_path)
    assert 'вернулся с 2' in str(err.value)
    assert 'X' * 500 in str(err.value) and 'X' * 501 not in str(err.value)
