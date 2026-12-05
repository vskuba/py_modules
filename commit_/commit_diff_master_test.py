"""Тесты `commit_diff_master`: что поедет на выкладку — офлайн.

git водит только по локальным репозиториям в tmp_path: форматы raw/numstat даёт сам git,
модуль их разбирает. Ссылка сравнения и отчёт — на подставных выводах и готовых
словарях; сети и живых репозиториев тест не трогает.
"""
import subprocess

import pytest

from commit_ import commit_diff_master as m


def _git(cwd, *argv):
    got = subprocess.run(['git', *argv], cwd=str(cwd), capture_output=True, text=True)
    assert got.returncode == 0, (argv, got.stderr)
    return got.stdout


def _commit(work, files: dict, msg: str):
    for name, blob in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob if isinstance(blob, bytes) else blob.encode())
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', msg)


@pytest.fixture
def repo(tmp_path):
    """origin + клон: в `master` база, в `feature` — правка из текста, бинарника,
    миграции, Dockerfile и gitlink-сабмодуля; обе ветки запушены."""
    origin, work, lib = tmp_path / 'origin.git', tmp_path / 'work', tmp_path / 'lib'
    _git(tmp_path, 'init', '-q', '--bare', '-b', 'master', str(origin))
    _git(tmp_path, 'init', '-q', '-b', 'main', str(lib))
    _git(lib, 'config', 'user.email', 't@t')
    _git(lib, 'config', 'user.name', 't')
    _commit(lib, {'lib.txt': 'lib\n'}, 'lib: init')
    _git(tmp_path, 'clone', '-q', str(origin), str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    _commit(work, {'app.py': 'a\nb\nc\n'}, 'init: база')
    _git(work, 'push', '-q', 'origin', 'master')
    _git(work, 'checkout', '-qb', 'feature')
    _commit(work, {'app.py': 'a\nX\nc\nd\n', 'migrations/v1_add_x.py': 'x\ny\nz\n',
                   'Dockerfile': 'FROM img\n', 'bin.dat': b'\x00\x01\x02'},
            'feature: собрать сверку выкладки')
    # gitlink без submodule-машинерии: режим 160000 в индексе — ровно то, что видит git.
    _git(work, 'update-index', '--add', '--cacheinfo',
         f'160000,{_git(lib, "rev-parse", "HEAD").strip()},sub')
    _git(work, 'commit', '-qm', 'feature: сабмодуль тронули')
    _git(work, 'push', '-qu', 'origin', 'feature')
    return work


def test_view_lists_commits_files_and_flags(repo):
    """Коммиты, разбор raw/numstat и флаги: текст, бинарник, миграция, сборка, сабмодуль."""
    view = m.commit_diff_master(branch='feature', base='master', root=str(repo))
    assert view['branch'] == 'feature' and view['base'] == 'master'
    assert view['ahead'] == 2 and view['behind'] == 0
    assert [c['subject'] for c in view['commits']] == \
        ['feature: сабмодуль тронули', 'feature: собрать сверку выкладки']
    assert view['merge_base'] == _git(repo, 'rev-parse', 'master').strip()[:7]

    files = {f['path']: f for f in view['files']}
    assert (files['app.py']['added'], files['app.py']['removed']) == (2, 1)
    assert files['bin.dat']['binary'] is True and files['bin.dat']['added'] == 0
    assert files['sub']['submodule'] is True

    assert {fl['kind'] for fl in view['flags']} == {'миграции', 'сборка', 'сабмодули'}
    mig = next(fl for fl in view['flags'] if fl['kind'] == 'миграции')
    assert mig['paths'] == ['migrations/v1_add_x.py']

    assert view['totals']['files'] == 5 and view['totals']['removed'] == 1
    assert view['totals']['added'] == sum(f['added'] for f in view['files'])
    # origin — локальный путь: http-ссылки не выходит, пустая строка честнее 404.
    assert view['link'] == ''


def test_defaults_take_current_branch_and_first_found_base(repo):
    """Без аргументов: ветка — текущая, база — первая найденная, `origin/master`."""
    view = m.commit_diff_master(root=str(repo))
    assert view['branch'] == 'feature' and view['base'] == 'origin/master'


def test_behind_when_base_ran_ahead(repo):
    """Коммит в базу: `behind` ненулевой, отчёт предупреждает, что сверяешь не то."""
    _git(repo, 'checkout', '-q', 'master')
    _commit(repo, {'base.txt': 'base\n'}, 'master: база ушла')
    _git(repo, 'push', '-q', 'origin', 'master')
    _git(repo, 'checkout', '-q', 'feature')

    view = m.commit_diff_master(branch='feature', base='master', root=str(repo))
    assert view['behind'] == 1 and view['ahead'] == 2
    assert '⚠ база ушла вперёд' in m.commit_diff_master_report(view)


def test_runtime_when_no_base_found(tmp_path):
    """Ни master, ни main в репо нет — RuntimeError прямо, а не битый аргумент `..HEAD`."""
    solo = tmp_path / 'solo'
    _git(tmp_path, 'init', '-q', '-b', 'solo', str(solo))
    _commit(solo, {'a.txt': 'a\n'}, 'init')
    with pytest.raises(RuntimeError, match='не найдена база'):
        m.commit_diff_master(root=str(solo))


def test_link_forms_ssh_https_and_fallbacks(monkeypatch):
    """Ссылка: ssh-remote → https, GitHub — прямо, GitLab — через `/-`, чужое — пусто."""
    cases = [
        ('git@github.com:org/repo.git\n',
         'https://github.com/org/repo/compare/aaa1111...bbb2222'),
        ('https://github.com/org/repo\n',
         'https://github.com/org/repo/compare/aaa1111...bbb2222'),
        ('git@gitlab.com:group/proj.git\n',
         'https://gitlab.com/group/proj/-/compare/aaa1111...bbb2222'),
        ('https://gitlab.com/group/proj.git\n',
         'https://gitlab.com/group/proj/-/compare/aaa1111...bbb2222'),
        ('svn://svn.corp/repo\n', ''),
    ]
    for raw, want in cases:
        monkeypatch.setattr(m, '_git', lambda *args, _raw=raw: _raw)
        got = m.commit_diff_master_link('aaa1111', 'bbb2222', '.')
        assert got == want, raw


def test_report_words_every_block():
    """Отчёт словами: шапка, ссылка, предупреждение, коммиты с обрезкой, файлы, флаги."""
    view = {'branch': 'feature/x', 'base': 'origin/master',
            'merge_base': 'bbb2222', 'head': 'aaa1111', 'ahead': 2, 'behind': 1,
            'link': 'https://github.com/o/r/compare/bbb2222...aaa1111',
            'commits': [{'sha': 'aaa1111', 'subject': 'x' * 80},
                        {'sha': 'bbb2222', 'subject': 'commit_: правка'}],
            'files': [{'path': 'bin.png', 'added': 0, 'removed': 0,
                       'binary': True, 'submodule': False},
                      {'path': 'py_modules', 'added': 0, 'removed': 0,
                       'binary': False, 'submodule': True},
                      {'path': 'a/b.py', 'added': 5, 'removed': 2,
                       'binary': False, 'submodule': False}],
            'totals': {'files': 3, 'added': 5, 'removed': 2},
            'flags': [{'kind': 'миграции', 'why': 'применятся к живой базе',
                       'paths': ['migrations/1.py']}]}
    text = m.commit_diff_master_report(view)
    lines = text.splitlines()

    assert 'впереди 2' in lines[0] and 'позади 1' in lines[0]
    assert 'смотреть глазами: https://github.com/o/r/compare' in text
    assert '⚠ база ушла вперёд' in text
    assert f'  aaa1111  {"x" * 72}' in lines and 'x' * 73 not in text
    assert '  всего: 3 файлов, +5 −2' in lines
    assert '    bin.png  бинарный' in lines
    assert '    py_modules (сабмодуль)' in lines
    assert '    a/b.py  +5 −2' in lines
    assert '⚠ миграции: применятся к живой базе' in lines
    assert '      · migrations/1.py' in lines


def test_report_quiet_when_link_absent_and_base_fresh():
    """Пустая ссылка и behind=0 — ни строки «смотреть глазами», ни предупреждения."""
    view = {'branch': 'br', 'base': 'master', 'merge_base': 'bbb2222',
            'head': 'aaa1111', 'ahead': 1, 'behind': 0, 'link': '',
            'commits': [], 'files': [], 'totals': {'files': 0, 'added': 0, 'removed': 0},
            'flags': []}
    text = m.commit_diff_master_report(view)
    assert 'смотреть глазами' not in text and 'база ушла' not in text


def test_matches_plain_and_broken_regex():
    """Флаг по пути: обычная регулярка ищет, битая — не совпадение, а не падение."""
    assert m._matches('migrations/', 'a/migrations/b.py') is True
    assert m._matches('migrations/', 'a/b.py') is False
    assert m._matches('([', 'x') is False
