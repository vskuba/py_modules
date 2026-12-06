"""Тесты `uvicorn_stale`: правка против процесса панели и мёртвые .pyc — офлайн.

docker и git подставлены: проверяется разбор `docker ps`/`inspect` (UTC-время
старта, отказ без контейнера), разбор `git status --porcelain` (переименования,
кавычки, служебные каталоги) и само решение «старее ли процесса» по mtime,
список .pyc, переживших свои модули.
"""
import contextlib
import os
import subprocess
from datetime import datetime, timedelta, timezone

import uvicorn_.uvicorn_stale as stale_mod
from uvicorn_.uvicorn_stale import uvicorn_stale_check

STARTED = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _touch(path, offset_s):
    """Файл с mtime `offset_s` секунд относительно старта контейнера."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('x', encoding='utf-8')
    ts = (STARTED + timedelta(seconds=offset_s)).timestamp()
    os.utime(path, (ts, ts))


@contextlib.contextmanager
def _fake_run(run):
    """subprocess.run подменён на время теста — docker и git не дёргаются."""
    old = subprocess.run
    subprocess.run = run
    try:
        yield run
    finally:
        subprocess.run = old


def _scenario(monkeypatch, started, changed):
    monkeypatch.setattr(stale_mod, '_started_at', lambda service: started)
    monkeypatch.setattr(stale_mod, '_changed', lambda base: list(changed))


# ————— решение о рестарте —————

def test_uvicorn_stale_flags_files_fresher_than_start(tmp_path, monkeypatch):
    """Файл изменён после старта контейнера — панель бежит старый код: рестарт."""
    _touch(tmp_path / 'fresh.py', 60)
    _touch(tmp_path / 'old.py', -3600)
    _touch(tmp_path / 'pkg' / 'renamed.py', 10)
    _scenario(monkeypatch, STARTED, ['fresh.py', 'old.py', 'deleted.py',
                                     'pkg/renamed.py'])
    got = uvicorn_stale_check(tmp_path)
    assert got['stale'] == ['fresh.py', 'pkg/renamed.py']
    assert got['restart'] and got['started'] == STARTED.isoformat()


def test_uvicorn_stale_quiet_when_nothing_fresh(tmp_path, monkeypatch):
    """Изменения есть, но все старше старта — панель бежит последний код."""
    _touch(tmp_path / 'old.py', -10)
    _scenario(monkeypatch, STARTED, ['old.py'])
    got = uvicorn_stale_check(tmp_path)
    assert got['stale'] == [] and not got['restart']


def test_uvicorn_stale_silent_without_container(tmp_path, monkeypatch):
    """Панель не поднята — «старее» не бывает: сверять mtime не с чем."""
    _touch(tmp_path / 'fresh.py', 60)
    _scenario(monkeypatch, None, ['fresh.py'])
    got = uvicorn_stale_check(tmp_path)
    assert got == {'started': '', 'stale': [], 'dead_pyc': [], 'restart': False}


# ————— мёртвые .pyc —————

def test_uvicorn_stale_lists_only_orphaned_pyc(tmp_path, monkeypatch):
    """.pyc без своего .py рядом — в список; живой, __init__ и кэш вне дерева — мимо."""
    _touch(tmp_path / 'pkg' / '__init__.py', 0)
    _touch(tmp_path / 'pkg' / 'live.py', 0)
    (tmp_path / 'pkg' / '__pycache__').mkdir(parents=True, exist_ok=True)
    for name in ('live.cpython-312.pyc', '__init__.cpython-312.pyc',
                 'ghost.cpython-311.pyc'):
        (tmp_path / 'pkg' / '__pycache__' / name).write_bytes(b'x')
    _touch(tmp_path / '.venv' / 'lib' / 'ghost2.py', 0)
    (tmp_path / '.venv' / 'lib' / '__pycache__').mkdir(parents=True, exist_ok=True)
    (tmp_path / '.venv' / 'lib' / '__pycache__' / 'ghost3.cpython-311.pyc').write_bytes(b'x')
    _scenario(monkeypatch, STARTED, [])
    got = uvicorn_stale_check(tmp_path)
    assert got['dead_pyc'] == ['pkg/__pycache__/ghost.cpython-311.pyc']


# ————— время старта контейнера —————

class _Run:
    """Подмена subprocess.run: stdout по подстроке команды; чужая команда — беда."""

    def __init__(self, table, raises=None):
        self.table, self.raises, self.calls = table, raises or {}, []

    def __call__(self, cmd, **kw):
        joined = ' '.join(cmd)
        self.calls.append(joined)
        for key, exc in self.raises.items():
            if key in joined:
                raise exc
        for key, out in self.table.items():
            if key in joined:
                return subprocess.CompletedProcess(cmd, 0, out, '')
        raise AssertionError(f'команда не ожидалась: {joined}')


def test_uvicorn_stale_reads_container_start_utc():
    """`Z` на конце — UTC, не локальный пояс: сверка с mtime иначе врёт на часы."""
    run = _Run({'docker ps': 'app-uvicorn-1\tc4fe\nnginx\t9a\n',
                'docker inspect': '2026-01-02T03:04:05Z\n'})
    with _fake_run(run):
        got = stale_mod._started_at('uvicorn')
    assert got == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert run.calls == ['docker ps --format {{.Names}}\t{{.ID}}',
                         'docker inspect -f {{.State.StartedAt}} c4fe']


def test_uvicorn_stale_start_none_without_matching_container():
    """Контейнера сервиса нет — None, и inspect не дёргается вовсе."""
    run = _Run({'docker ps': 'nginx\t9a\n'})
    with _fake_run(run):
        assert stale_mod._started_at('uvicorn') is None
    assert len(run.calls) == 1


def test_uvicorn_stale_start_none_when_docker_absent():
    """Docker не установлен — не беда, а «сверить не с чем»: None, OSError внутрь."""
    run = _Run({'docker ps': ''}, raises={'docker ps': FileNotFoundError()})
    with _fake_run(run):
        assert stale_mod._started_at('uvicorn') is None


def test_uvicorn_stale_start_none_on_broken_inspect():
    """Inspect срыкнул или опустел — None: гадать время старта незачем."""
    run = _Run({'docker ps': 'app-uvicorn\t1\n', 'docker inspect': ''},
               raises={'docker inspect': subprocess.CalledProcessError(1, 'x')})
    with _fake_run(run):
        assert stale_mod._started_at('uvicorn') is None
    run = _Run({'docker ps': 'app-uvicorn\t1\n', 'docker inspect': 'нет-дата\n'})
    with _fake_run(run):
        assert stale_mod._started_at('uvicorn') is None


# ————— изменённые файлы git-дерева —————

def test_uvicorn_stale_parses_porcelain_renames_and_skips_dirs(tmp_path):
    """Переименование — новое имя; кавычки сняты; .venv/.git/node_modules — мимо."""
    out = (' M app.py\n?? new.py\n D deleted.py\nR  old.py -> renamed.py\n'
           ' M .venv/lib/x.py\n M node_modules/y.js\n M .git/config\n'
           'M  "my file.py"\n')
    with _fake_run(_Run({'git status': out})):
        got = stale_mod._changed(tmp_path)
    assert got == ['app.py', 'new.py', 'deleted.py', 'renamed.py', 'my file.py']
