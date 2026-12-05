"""Тесты `commit_scope`: кто ещё в дереве и что уедет в коммит без дока.

Только живой git в tmp_path: porcelain и cached-diff даёт сам git, модуль их разбирает
и решает по ним. Сети и чужих каталогов тест не трогает.
"""
import subprocess

import pytest

from commit_ import commit_scope as m


def _git(cwd, *argv):
    got = subprocess.run(['git', *argv], cwd=str(cwd), capture_output=True, text=True)
    assert got.returncode == 0, (argv, got.stderr)
    return got.stdout


@pytest.fixture
def repo(tmp_path):
    """Дерево после общей истории: изменён a/one.py, стеджен rename c/, кинуты b/new.py
    и top.txt изменён — параллельная смена видна целиком."""
    work = tmp_path / 'work'
    _git(tmp_path, 'init', '-q', '-b', 'master', str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    for name in ('a/one.py', 'b/tracked.txt', 'c/old.py', 'top.txt'):
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{name}\n')
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', 'init')
    with (work / 'a/one.py').open('a') as f:
        f.write('chuzhoe\n')
    (work / 'b/new.py').write_text('новое\n')
    _git(work, 'mv', 'c/old.py', 'c/new.py')
    with (work / 'top.txt').open('a') as f:
        f.write('svoe\n')
    return work


def test_changes_show_status_area_and_last_touch(repo):
    """Porcelain разобран: статус, путь у rename — новый, площадь — верхний слой,
    `last` — кто и чем трогал файл последний раз; порядок — по площадям."""
    got = m.commit_scope_changes(str(repo))
    assert [c['file'] for c in got] == ['a/one.py', 'b/new.py', 'c/new.py', 'top.txt']
    by = {c['file']: c for c in got}

    assert by['a/one.py']['status'] == 'M' and by['a/one.py']['area'] == 'a'
    assert by['a/one.py']['last'] == 't: init'
    assert by['b/new.py']['status'] == '??' and by['b/new.py']['last'] == ''
    assert by['c/new.py']['status'] == 'R'
    assert by['c/new.py']['last'] == ''          # у нового пути истории ещё нет
    assert by['top.txt']['area'] == 'top.txt'    # файл верхнего уровня — сам себе площадь


def test_changes_clean_tree_is_empty(tmp_path):
    """Чистое дерево — пустой список, ни одной строки выдумки."""
    work = tmp_path / 'clean'
    _git(tmp_path, 'init', '-q', '-b', 'master', str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    (work / 'a.py').write_text('a\n')
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', 'init')
    assert m.commit_scope_changes(str(work)) == []


@pytest.fixture
def staged(tmp_path):
    """Репозиторий со стедженной партией: два модуля в src/, корневой py вне src,
    док notes.md упоминает только один модуль; src/module_three.py — не стеджен."""
    work = tmp_path / 'work'
    _git(tmp_path, 'init', '-q', '-b', 'master', str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    (work / 'docs').mkdir()
    (work / 'docs/readme.md').write_text('readme\n')
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', 'init')
    for path in ('src/module_one.py', 'src/module_two.py', 'src/module_three.py',
                 'root_mod.py'):
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text('code\n')
    (work / 'docs/notes.md').write_text('Изменён module_one: сверка Areas.\n')
    _git(work, 'add', 'src/module_one.py', 'src/module_two.py', 'root_mod.py',
         'docs/notes.md')
    return work


def test_guard_flags_staged_module_without_doc(staged):
    """Дыра — стедженный src-модуль, чьего имени нет ни в одном стедженном .md;
    всё остальное (упомянутый, вне src, не стедженный) — не дыра."""
    assert m.commit_scope_guard(str(staged)) == \
        [{'module': 'module_two', 'docs_touched': False}]


def test_guard_silent_when_doc_covers_all(staged):
    """Строка про второй модуль появилась в доке — дыр нет."""
    (staged / 'docs/notes.md').write_text('Изменён module_one и module_two.\n')
    _git(staged, 'add', 'docs/notes.md')
    assert m.commit_scope_guard(str(staged)) == []


def test_guard_clean_repo_is_empty(tmp_path):
    """Ничего не стеджено — и дыр нет."""
    work = tmp_path / 'clean'
    _git(tmp_path, 'init', '-q', '-b', 'master', str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    (work / 'a.py').write_text('a\n')
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', 'init')
    assert m.commit_scope_guard(str(work)) == []
