"""`project_run_test`: сборка команды и контракт — подставленный subprocess, реальных процессов нет.

Проверяется то, на чём ошибаются живые запуски: ровно один источник кода, `-u`
перед командой, `argv` строками, относительный путь — от корня проекта, обёртка
`asyncio.run` для `--async`, а срыв по таймауту — код 124, как у `timeout(1)`.
"""
import subprocess
from pathlib import Path

import pytest

import project_.project_run as mod


def _fake(monkeypatch, tmp_path, rc=0, raises=None):
    """`subprocess.run`, `project_root`, `project_python`, `project_env` — подставки; возврат — `calls`."""
    calls, strips = [], []

    def run(argv, *args, **kwargs):
        if raises is not None:
            raise raises
        calls.append(([str(item) for item in argv], kwargs))
        return subprocess.CompletedProcess(argv, rc, '', '')

    def project_env(extra=None, strip=()):
        strips.append(strip)
        return {'X': '1'}

    monkeypatch.setattr(mod.subprocess, 'run', run)
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    monkeypatch.setattr(mod, 'project_python', lambda: Path('/proj/python'))
    monkeypatch.setattr(mod, 'project_env', project_env)
    return calls, strips


# ————— источник кода —————

def test_requires_exactly_one_source(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        mod.project_run_python()                              # ни одного
    with pytest.raises(ValueError):
        mod.project_run_python(source='print(1)', module='pytest')   # два разом
    assert not calls                                          # и без запуска процесса


def test_module_and_argv_reach_the_command(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    assert mod.project_run_python(module='pytest', argv=['tests/', '-k', 'x']) == 0
    argv, kwargs = calls[0]
    assert argv == ['/proj/python', '-u', '-m', 'pytest', 'tests/', '-k', 'x']
    assert kwargs['cwd'] == str(tmp_path)                     # каталог — корень проекта
    assert kwargs['env'] == {'X': '1'}
    assert kwargs['timeout'] is None                          # 0 — без ограничения


def test_argv_items_are_coerced_to_strings(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    mod.project_run_python(source='print(1)', argv=['x', 2])
    assert calls[0][0][-2:] == ['x', '2']


def test_relative_path_resolves_from_project_root(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    mod.project_run_python(path='scripts/x.py')
    assert calls[0][0][2:] == [str(tmp_path / 'scripts/x.py')]


def test_absolute_path_is_kept_whole(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    mod.project_run_python(path='/elsewhere/x.py')
    assert calls[0][0][2:] == ['/elsewhere/x.py']


# ————— обёртка для асинхронного тела —————

def test_async_wrap_indents_body_and_runs_main():
    wrapped = mod._async_wrap('a = 1\nb = 2')
    assert wrapped == ('import asyncio\n\n\nasync def _main():\n    a = 1\n    b = 2'
                       '\n\n\nasyncio.run(_main())\n')


def test_async_wrap_of_empty_body_is_pass():
    assert '    pass' in mod._async_wrap('')


def test_is_async_wraps_the_source_sent_to_python(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    mod.project_run_python(source='x = await f()', is_async=True)
    sent = calls[0][0][3]
    assert 'async def _main():\n    x = await f()' in sent
    assert 'asyncio.run(_main())' in sent


def test_without_is_async_source_goes_as_is(tmp_path, monkeypatch):
    calls, _ = _fake(monkeypatch, tmp_path)
    mod.project_run_python(source='x = await f()')           # флаг не поднят — и не оборачиваем
    assert calls[0][0][2:] == ['-c', 'x = await f()']


# ————— таймаут и окружение —————

def test_timeout_expired_returns_124(tmp_path, monkeypatch, capsys):
    _fake(monkeypatch, tmp_path,
          raises=subprocess.TimeoutExpired(cmd='python', timeout=5))
    assert mod.project_run_python(source='pass', timeout=5) == 124
    assert '5' in capsys.readouterr().err                     # слово о срыве — в stderr


def test_strip_reaches_the_environment(tmp_path, monkeypatch):
    _, strips = _fake(monkeypatch, tmp_path)
    mod.project_run_python(source='pass', strip=('AGENT_*',))
    assert strips == [('AGENT_*',)]
