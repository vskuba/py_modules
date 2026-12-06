"""`project__test`: корень, интерпретатор, окружение — офлайн, только tmp-каталоги и локальный git.

Всё, что модуль отвечает, не выходя из чекаута: корень считается от места модуля,
а не от рабочего каталога; поиск venv проверяет исполняемость, а не существование
папки; унаследованный `PYTHONPATH` дописывается в хвост, а не затирается. Сети,
docker и чтения чужих `.env` здесь нет: git зовётся только локально и только
справочно (`rev-parse`).
"""
import os
import re
import sys
from pathlib import Path

import pytest

import project_.project_ as mod


def _venv(path: Path) -> Path:
    """Фейковый venv: `path/bin/python` — исполняемый файл."""
    exe = path / 'bin' / 'python'
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text('#!/bin/sh\n', encoding='utf-8')
    exe.chmod(0o755)
    return exe


def _git_answer(monkeypatch, answer: str):
    monkeypatch.setattr(mod, 'project_git', lambda cwd, *args: answer)


# ————— корень —————

def test_root_is_derived_from_module_place_not_from_cwd(tmp_path, monkeypatch):
    """Корень — от места модуля, обход вверх от рабочего каталога в нём не участвует."""
    monkeypatch.chdir(tmp_path)
    assert mod.project_root() == Path(mod.__file__).resolve().parents[2]


@pytest.mark.parametrize('common, expect', [
    ('', 'base'),                     # вне git — тот же корень
    ('.git', 'base'),                 # обычная копия: относительный `.git`
    ('sub/.git', 'sub'),              # относительный common dir внутри чекаута
], ids=['no-git', 'plain-git', 'nested-relative'])
def test_main_root_without_absolute_common_dir(tmp_path, monkeypatch, common, expect):
    _git_answer(monkeypatch, common)
    got = mod.project_main_root(root=tmp_path)
    assert got == (tmp_path / 'sub').resolve() if expect == 'sub' else tmp_path


def test_main_root_of_a_worktree_is_the_main_checkout(tmp_path, monkeypatch):
    """Выкладка: `--git-common-dir` отвечает абсолютный `.git` основной — её и отдаём."""
    main = tmp_path / 'main'
    _git_answer(monkeypatch, str(main / '.git'))
    assert mod.project_main_root(root=tmp_path / 'wt') == main


def test_main_root_ignores_common_dir_not_named_git(tmp_path, monkeypatch):
    """Не `.git` в хвосте — не угадываем родителя, отдаём base."""
    _git_answer(monkeypatch, str(tmp_path / 'gitdir'))
    assert mod.project_main_root(root=tmp_path) == tmp_path


# ————— интерпретатор —————

def test_python_prefers_active_virtualenv(tmp_path, monkeypatch):
    active, root = tmp_path / 'active', tmp_path / 'proj'
    _venv(active)
    _venv(root / '.venv')
    monkeypatch.setenv('VIRTUAL_ENV', str(active))
    monkeypatch.setattr(mod, 'project_root', lambda: root)
    assert mod.project_python() == active / 'bin' / 'python'


def test_python_ignores_virtualenv_without_executable(tmp_path, monkeypatch):
    """`VIRTUAL_ENV` без исполняемого `bin/python` — не цель, идём дальше."""
    root = tmp_path / 'proj'
    expected = _venv(root / '.venv')
    monkeypatch.setenv('VIRTUAL_ENV', str(tmp_path / 'ghost'))
    monkeypatch.setattr(mod, 'project_root', lambda: root)
    assert mod.project_python() == expected


def test_python_falls_from_venv_dot_to_venv(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    expected = _venv(root / 'venv')
    (root / '.venv').mkdir(parents=True)          # папка есть, исполняемого нет
    monkeypatch.delenv('VIRTUAL_ENV', raising=False)
    monkeypatch.setattr(mod, 'project_root', lambda: root)
    monkeypatch.setattr(mod, 'project_main_root', lambda root=None: root)
    assert mod.project_python() == expected


def test_python_falls_to_main_checkout_venv(tmp_path, monkeypatch):
    """В выкладке своего `.venv` нет — берём его из основной."""
    bare, main = tmp_path / 'wt', tmp_path / 'main'
    expected = _venv(main / '.venv')
    monkeypatch.delenv('VIRTUAL_ENV', raising=False)
    monkeypatch.setattr(mod, 'project_root', lambda: bare)
    monkeypatch.setattr(mod, 'project_main_root', lambda root=None: main)
    assert mod.project_python() == expected


def test_python_falls_to_current_interpreter(tmp_path, monkeypatch):
    """Ни одного venv — честный запасной путь: текущий интерпретатор."""
    monkeypatch.delenv('VIRTUAL_ENV', raising=False)
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path / 'nowhere')
    monkeypatch.setattr(mod, 'project_main_root', lambda root=None: tmp_path / 'main')
    assert mod.project_python() == Path(sys.executable)


# ————— окружение дочернего процесса —————

def test_env_prepends_project_paths_and_keeps_inherited(tmp_path, monkeypatch):
    """Свои пути впереди, унаследованный `PYTHONPATH` — в хвост, а не вместо."""
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    monkeypatch.setenv('PYTHONPATH', '/inherited')
    env = mod.project_env()
    assert env['PYTHONPATH'] == os.pathsep.join(
        [str(tmp_path), str(tmp_path / 'py_modules'), '/inherited'])
    assert env['PATH'] == os.environ['PATH']            # остальное наследуется


def test_env_coerces_extra_to_strings(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    env = mod.project_env(extra={'N': 5, 'F': 1.5})
    assert env['N'] == '5' and env['F'] == '1.5'


def test_env_strips_named_and_prefixed_variables(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    monkeypatch.setenv('NOISE', 'x')
    monkeypatch.setenv('AGENT_ONE', 'y')
    monkeypatch.setenv('AGENT_TWO', 'z')
    env = mod.project_env(strip=('NOISE', 'AGENT_*'))
    assert 'NOISE' not in env and 'AGENT_ONE' not in env and 'AGENT_TWO' not in env


def test_env_extra_survives_the_strip(tmp_path, monkeypatch):
    """`extra` применяется после `strip`: то, что срезали, можно вернуть значением."""
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    monkeypatch.setenv('AGENT_ONE', 'y')
    env = mod.project_env(extra={'AGENT_ONE': 'clean'}, strip=('AGENT_*',))
    assert env['AGENT_ONE'] == 'clean'


def test_env_extra_can_override_pythonpath(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, 'project_root', lambda: tmp_path)
    env = mod.project_env(extra={'PYTHONPATH': '/only'})
    assert env['PYTHONPATH'] == '/only'


# ————— один вопрос к git —————

def test_git_answers_from_the_real_repo():
    """Локальный `rev-parse` в этом репозитории — 40 hex, без сети."""
    assert re.fullmatch(r'[0-9a-f]{40}', mod.project_git(Path(mod.__file__).resolve().parents[1],
                                                         'rev-parse', 'HEAD'))


def test_git_is_silent_outside_a_repository(tmp_path):
    assert mod.project_git(tmp_path, 'rev-parse', 'HEAD') == ''


def test_git_is_silent_when_command_fails():
    root = Path(mod.__file__).parents[2]
    assert mod.project_git(root, 'rev-parse', '--verify', 'definitely-missing-ref') == ''


def test_git_is_silent_on_missing_directory():
    """Каталога нет — `FileNotFoundError` из `subprocess` не выпадает наружу."""
    assert mod.project_git('/no/such/dir-at-all', 'rev-parse', 'HEAD') == ''
