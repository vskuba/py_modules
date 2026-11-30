"""`dsh_worktree`: land сливает работу и возвращает чужие правки, drop снимает копию.

git здесь настоящий, в `tmp_path`: слияние и съём копии на подставном subprocess не
проверяются — разойдутся именно те места, где git говорит одно, а код ждёт другого
(конфликт, автостэш, подмодуль).
"""
import os
import subprocess

import pytest

from dsh_.dsh_worktree import DshWorktreeError, dsh_worktree_dirt, dsh_worktree_drop, \
    dsh_worktree_land, dsh_worktree_new


def _git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout


def _rc(cwd, *args) -> int:
    return subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True).returncode


@pytest.fixture
def git_identity(monkeypatch):
    """git коммитит сам — и в заготовке репозитория, и внутри `dsh_worktree_land`."""
    for key, value in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
                       'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}.items():
        monkeypatch.setenv(key, value)


def _repo(tmp_path) -> 'os.PathLike':
    """Репозиторий с двумя файлами: `f.txt` правит субагент, `keep.txt` — владелец копии."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'master')
    _git(repo, 'commit', '-q', '--allow-empty', '-m', 'init')
    (repo / 'f.txt').write_text('A\n')
    (repo / 'keep.txt').write_text('base\n')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-q', '-m', 'base')
    return repo


def _copy(repo, name: str) -> str:
    return dsh_worktree_new(str(repo), name)['path']


def _submoduled(tmp_path, name: str) -> str:
    """Копия репозитория с подмодулем `subm`, в котором побывало `submodule update --init`."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'master')
    _git(repo, 'commit', '-q', '--allow-empty', '-m', 'init')
    sub = tmp_path / 'sub'
    sub.mkdir()
    _git(sub, 'init', '-q', '-b', 'master')
    (sub / 's.txt').write_text('s\n')
    _git(sub, 'add', '-A')
    _git(sub, 'commit', '-q', '-m', 'подмодуль')
    _git(repo, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(sub), 'subm')
    _git(repo, 'commit', '-q', '-m', 'подмодуль')
    copy = _copy(repo, name)
    _git(copy, '-c', 'protocol.file.allow=always', 'submodule', 'update', '--init', '-q')
    return copy


def test_land_skips_outward_links_and_merges(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'master')
    _git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
    outside = tmp_path / 'host-venv'
    outside.mkdir()
    tree = dsh_worktree_new(str(repo), 'правка')
    copy = tree['path']
    (open(os.path.join(copy, 'work.txt'), 'w')).write('работа\n')
    os.symlink(outside, os.path.join(copy, '.venv'))                  # хостовая ссылка — не работа
    os.symlink('work.txt', os.path.join(copy, 'inner-link'))          # ссылка внутрь — работа
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
    old = os.environ.copy()
    os.environ.update(env)
    try:
        dsh_worktree_land(copy, 'работа субагента')
    finally:
        os.environ.clear()
        os.environ.update(old)
    files = _git(repo, 'ls-files').split()
    assert 'work.txt' in files and 'inner-link' in files
    assert '.venv' not in files
    assert not os.path.exists(copy)


def test_land_refuses_main_copy_and_empty_path(tmp_path):
    """Основная копия (ветка не `dsh/…`) и пустой путь — отказ до любого git, меняющего дерево."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'master')
    _git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
    (repo / 'dirty.txt').write_text('чужая правка\n')
    with pytest.raises(DshWorktreeError, match='не копия субагента'):
        dsh_worktree_land(str(repo), 'работа')
    with pytest.raises(DshWorktreeError, match='сливать нечего'):
        dsh_worktree_land('', 'работа')
    assert _git(repo, 'status', '--porcelain').strip() == '?? dirty.txt'


def test_land_keeps_owner_dirty_files_and_deletes_branch(tmp_path, git_identity):
    """Чужой незакоммиченный файл — не часть работы: land его не трогает, ветку удаляет."""
    repo = _repo(tmp_path)
    copy = _copy(repo, 'грязная основная')
    (repo / 'keep.txt').write_text('правка владельца\n')              # чужое, к работе не относится
    open(os.path.join(copy, 'f.txt'), 'w').write('B\n')

    result = dsh_worktree_land(copy, 'работа субагента')

    assert (repo / 'keep.txt').read_text() == 'правка владельца\n'    # цела в дереве
    assert 'keep.txt' not in _git(repo, 'show', '--name-only', '--format=', 'HEAD').split()  # и в слитое
    assert 'B' in (repo / 'f.txt').read_text()                        # работа на месте
    assert not _git(repo, 'stash', 'list').strip()                    # автостэш разобран, хвостов нет
    assert result['merged'] == _git(repo, 'rev-parse', '--short', 'HEAD').strip()
    assert not os.path.isdir(copy) and not _git(repo, 'branch', '--list', 'dsh/*').strip()


def test_land_conflict_names_files_and_restores_main_copy(tmp_path, git_identity):
    """Конфликт слияния: отказ поимённо, в основной копии — прежний HEAD и прежняя грязь."""
    repo = _repo(tmp_path)
    copy = _copy(repo, 'конфликт')
    open(os.path.join(copy, 'f.txt'), 'w').write('B\n')               # работу коммитит сам land
    _git(repo, 'checkout', '-q', '-b', 'mainline')
    (repo / 'f.txt').write_text('MAIN\n')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-q', '-m', 'правку в основную')
    head = _git(repo, 'rev-parse', 'HEAD').strip()
    (repo / 'keep.txt').write_text('правка владельца\n')              # её конфликт не касается

    with pytest.raises(DshWorktreeError) as bad:
        dsh_worktree_land(copy, 'работа субагента')

    assert 'f.txt' in str(bad.value) and 'CONFLICT' in str(bad.value).upper()   # файлы и причина
    assert _git(repo, 'rev-parse', 'HEAD').strip() == head             # HEAD не двинулся
    assert (repo / 'keep.txt').read_text() == 'правка владельца\n'     # автостэш вернулся в дерево
    assert _rc(repo, 'rev-parse', '-q', '--verify', 'MERGE_HEAD') != 0  # слияние откачено
    assert os.path.isdir(copy) and _git(repo, 'branch', '--list', 'dsh/*').strip()


def test_land_conflict_of_untracked_file_names_it(tmp_path, git_identity):
    """Файл ветки лежит в основной копии неотслеженным: git отказывает — имя обязано быть в ответе."""
    repo = _repo(tmp_path)
    copy = _copy(repo, 'неотслеженный')
    open(os.path.join(copy, 'new.txt'), 'w').write('работа\n')
    (repo / 'new.txt').write_text('моё\n')                             # тот же путь, но не в git

    with pytest.raises(DshWorktreeError) as bad:
        dsh_worktree_land(copy, 'работа субагента')

    assert 'new.txt' in str(bad.value)                                 # git пишет его в stderr
    assert (repo / 'new.txt').read_text() == 'моё\n'                   # ничто не перезаписано
    assert os.path.isdir(copy)


def test_land_keeps_owner_changes_when_autostash_conflicts(tmp_path, git_identity):
    """Слияние прошло, но правка владельца поверх него не легла: ничего не потеряно, всё откачено."""
    repo = _repo(tmp_path)
    copy = _copy(repo, 'автостэш')
    open(os.path.join(copy, 'keep.txt'), 'w').write('работа субагента\n')
    head = _git(repo, 'rev-parse', 'HEAD').strip()
    (repo / 'keep.txt').write_text('правка владельца\n')

    with pytest.raises(DshWorktreeError) as bad:
        dsh_worktree_land(copy, 'работа субагента')

    assert 'keep.txt' in str(bad.value)
    assert _git(repo, 'rev-parse', 'HEAD').strip() == head             # слитое откачено
    assert (repo / 'keep.txt').read_text() == 'правка владельца\n'      # правка вернулась в дерево
    assert not _git(repo, 'stash', 'list').strip()                      # и не осталась в засолке
    assert os.path.isdir(copy)


def test_drop_removes_clean_copy_with_submodule(tmp_path, git_identity):
    """Копия с подмодулем: git не отдаёт её без `--force`, а правок в ней нет — снимаем."""
    copy = _submoduled(tmp_path, 'подмодуль')

    assert dsh_worktree_dirt(copy) == []                               # это не незакоммиченная работа
    dsh_worktree_drop(copy)
    assert not os.path.isdir(copy)


def test_drop_refuses_copy_with_moved_submodule_pointer(tmp_path, git_identity):
    """Коммит внутри подмодуля — работа, хотя в копии видна одна строка ` M subm`: без force не снять."""
    copy = _submoduled(tmp_path, 'указатель')
    _git(os.path.join(copy, 'subm'), 'commit', '-q', '--allow-empty', '-m', 'указатель уехал')
    assert 'subm' in _git(copy, 'status', '--porcelain').split()   # git не говорит, что это работа

    assert dsh_worktree_dirt(copy) == ['subm']
    with pytest.raises(DshWorktreeError, match='subm'):
        dsh_worktree_drop(copy)
    assert os.path.isdir(copy)


def test_drop_refuses_copy_dirty_inside_submodule(tmp_path, git_identity):
    """Правка внутри подмодуля — настоящая работа: без force копия не снимается, файл назван."""
    copy = _submoduled(tmp_path, 'грязный подмодуль')
    open(os.path.join(copy, 'subm', 'работа.txt'), 'w').write('работа\n')

    assert dsh_worktree_dirt(copy) == ['subm/работа.txt']
    with pytest.raises(DshWorktreeError, match='subm/работа.txt'):
        dsh_worktree_drop(copy)
    assert os.path.isdir(copy)
    dsh_worktree_drop(copy, force=True)
    assert not os.path.isdir(copy)
