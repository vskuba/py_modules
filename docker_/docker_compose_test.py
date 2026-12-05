"""Тесты `docker_compose_python`: обёртка корутины, отступ, stdin и ответ о таймауте — офлайн.

Единственная дверь наружу — `subprocess.run`, она подменена. Проверяется своё:
генерируемый исходник (шапка из 5 строк, отступ тела, JSON-хвост), argv `python -`,
`cwd`, ветки таймаута и «docker нет», и то, как CLI разбирает stdin и код выхода.
"""
import io
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import docker_.docker_compose as dc


def _fake_run(*, returncode=0, stdout='', stderr=''):
    """Подмена `subprocess.run`: помнит вызовы, отвечает заготовкой."""
    calls = []

    def fake(command, **kw):
        calls.append((command, kw))
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return fake, calls


# ————— обёртка исходника —————


def test_python_code_wrapped_into_coroutine_with_indent(monkeypatch):
    """Кусок индексируется в тело корутины; генерируемый исходник — валидный Python."""
    fake, calls = _fake_run()
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    dc.docker_compose_python('svc', 'x = 1\n\nreturn {"x": x}')
    source = calls[0][1]['input']
    compile(source, '<t>', 'exec')          # синтаксис обёртки не сломан
    lines = source.splitlines()
    assert lines[5] == '    x = 1'
    assert lines[6] == '    '              # пустая строка куска тоже получает отступ
    assert lines[7] == '    return {"x": x}'
    assert '_json.dumps(_got, ensure_ascii=False, default=str)' in source


def test_python_traceback_offset_is_exactly_five_lines(monkeypatch):
    """Первая строка куска — шестая в исходнике: сдвиг трейсбека постоянен и равен 5."""
    fake, calls = _fake_run()
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    dc.docker_compose_python('svc', 'return 1')
    assert calls[0][1]['input'].splitlines()[5] == '    return 1'


def test_python_empty_code_gets_pass(monkeypatch):
    """Пустой кусок — тело из `pass`, иначе корутина синтаксически пуста."""
    fake, calls = _fake_run()
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    dc.docker_compose_python('svc', '')
    assert '    pass' in calls[0][1]['input'].splitlines()


# ————— вызов контейнера —————


def test_python_runs_interpreter_via_stdin(monkeypatch):
    """`exec -T <svc> python -` и текст на stdin: без heredoc снаружи."""
    fake, calls = _fake_run()
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    dc.docker_compose_python('cyber_worker', 'return 1')
    command, kw = calls[0]
    assert command == ['docker', 'compose', 'exec', '-T', 'cyber_worker', 'python', '-']
    assert kw['text'] is True and 'input' in kw


def test_python_root_becomes_cwd_empty_means_none(monkeypatch):
    """root уходит в cwd; пустой root — None (текущий каталог процесса)."""
    fake, calls = _fake_run()
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    dc.docker_compose_python('svc', 'return 1', root='/proj')
    assert calls[0][1]['cwd'] == '/proj'
    dc.docker_compose_python('svc', 'return 1', root='')
    assert calls[1][1]['cwd'] is None


def test_python_streams_and_rc_pass_through(monkeypatch):
    """rc, stdout и stderr контейнера — наружу без правок."""
    fake, _ = _fake_run(returncode=2, stdout='{"a": 1}\n', stderr='Traceback...\n')
    monkeypatch.setattr(dc.subprocess, 'run', fake)
    got = dc.docker_compose_python('svc', 'return 1')
    assert got == {'code': 2, 'output': '{"a": 1}\n', 'error': 'Traceback...\n'}


# ————— таймаут и отсутствие docker —————


def test_python_timeout_is_answer_not_exception(monkeypatch):
    """Потолок истёк: code=-1 и имя сервиса в error, вызов не рвётся."""
    def boom(command, **kw):
        raise subprocess.TimeoutExpired(command, 12)
    monkeypatch.setattr(dc.subprocess, 'run', boom)
    got = dc.docker_compose_python('persona_uvicorn', 'return 1', timeout=12.0)
    assert got['code'] == -1 and got['output'] == ''
    assert 'не ответил за 12 c' in got['error'] and 'persona_uvicorn' in got['error']


def test_python_docker_missing_reports_path(monkeypatch):
    def boom(command, **kw):
        raise FileNotFoundError('docker')
    monkeypatch.setattr(dc.subprocess, 'run', boom)
    got = dc.docker_compose_python('svc', 'return 1')
    assert got['code'] == -1 and 'docker не найден' in got['error']


# ————— CLI —————


def _cli(monkeypatch, capsys, argv, fake, stdin_text=''):
    """Прогон модуля как `__main__` (runpy), docker подменён глобально."""
    sys.modules.pop('docker_.docker_compose', None)
    monkeypatch.setattr(subprocess, 'run', fake)
    monkeypatch.setattr(sys, 'argv', argv)
    if stdin_text:
        monkeypatch.setattr(sys, 'stdin', io.StringIO(stdin_text))
    with pytest.raises(SystemExit) as ex:
        runpy.run_module('docker_.docker_compose', run_name='__main__')
    cap = capsys.readouterr()
    return ex.value.code, cap.out, cap.err


def test_cli_reads_code_from_stdin_on_dash(monkeypatch, capsys):
    """Код «-» — читаем stdin; в контейнер уходит обёрнутый исходник куска."""
    fake, calls = _fake_run()
    code, _, _ = _cli(monkeypatch, capsys, ['dc', 'svc', '-'], fake,
                      stdin_text='return {"x": 1}')
    assert code == 0
    assert '    return {"x": 1}' in calls[0][1]['input']


def test_cli_exit_code_follows_container(monkeypatch, capsys):
    """rc=3 контейнера — те же 3 снаружи; stderr контейнера доезжает до stderr."""
    fake, _ = _fake_run(returncode=3, stdout='ok\n', stderr='boom\n')
    code, out, err = _cli(monkeypatch, capsys, ['dc', 'svc', 'print(1)'], fake)
    assert code == 3 and out == 'ok\n' and err == 'boom\n'


def test_cli_negative_code_exits_one(monkeypatch, capsys):
    """-1 (таймаут/no docker) наружу не уходит — CLI чинит его в 1."""
    def boom(command, **kw):
        raise subprocess.TimeoutExpired(command, 120)
    code, _, err = _cli(monkeypatch, capsys, ['dc', 'svc', 'print(1)'], boom)
    assert code == 1 and 'не ответил' in err
