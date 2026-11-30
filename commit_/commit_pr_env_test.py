"""commit_pr_env: разбор lock-конфликтов синка и поиск маркеров — на локальных репозиториях, без gh."""
import json
import subprocess
from pathlib import Path

import pytest

from commit_.commit_pr_env import commit_pr_env_markers, commit_pr_env_sync


def _run(cwd, *argv):
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True)


def _commit(work, files: dict, msg: str):
    for name, text in files.items():
        (work / name).write_text(text)
    _run(work, 'git', 'add', '-A')
    _run(work, 'git', 'commit', '-qm', msg)


def _lock(hash_: str, extra: str = '') -> str:
    return json.dumps({'content-hash': hash_, 'packages': [{'name': 'a', 'v': '1'}], 'x': extra}, indent=1) + '\n'


@pytest.fixture
def repo(tmp_path):
    """origin с master и dev, разошедшимися в composer.lock; рабочая копия — клон."""
    origin, work = tmp_path / 'origin.git', tmp_path / 'work'
    _run(tmp_path, 'git', 'init', '-q', '--bare', '-b', 'master', str(origin))
    _run(tmp_path, 'git', 'clone', '-q', str(origin), str(work))
    _run(work, 'git', 'config', 'user.email', 't@t')
    _run(work, 'git', 'config', 'user.name', 't')
    _commit(work, {'composer.json': '{"require": {"a": "^1"}}\n', 'composer.lock': _lock('h0'),
                   'app.txt': 'base\n'}, 'init')
    _run(work, 'git', 'push', '-q', 'origin', 'master')
    _run(work, 'git', 'checkout', '-qb', 'dev')
    _commit(work, {'composer.lock': _lock('h-dev', 'dev')}, 'dev lock')
    _run(work, 'git', 'push', '-q', 'origin', 'dev')
    _run(work, 'git', 'checkout', '-q', 'master')
    _commit(work, {'composer.lock': _lock('h-master', 'master')}, 'master lock')
    _run(work, 'git', 'push', '-q', 'origin', 'master')
    return work


def test_lock_conflict_resolved_from_base(repo):
    got = commit_pr_env_sync(str(repo), 'master', 'dev', dry=True)
    assert got['state'] == 'dry'
    assert got['resolved'] == ['composer.lock']


def test_conflict_outside_locks_refuses(repo):
    _run(repo, 'git', 'checkout', '-q', 'dev')
    _commit(repo, {'app.txt': 'dev\n'}, 'dev app')
    _run(repo, 'git', 'push', '-q', 'origin', 'dev')
    _run(repo, 'git', 'checkout', '-q', 'master')
    _commit(repo, {'app.txt': 'master\n'}, 'master app')
    _run(repo, 'git', 'push', '-q', 'origin', 'master')
    with pytest.raises(RuntimeError, match='app.txt'):
        commit_pr_env_sync(str(repo), 'master', 'dev', dry=True)
    assert not (repo / '.git' / 'MERGE_HEAD').exists()


def test_manifest_differs_refuses(repo):
    _run(repo, 'git', 'checkout', '-q', 'dev')
    _commit(repo, {'composer.json': '{"require": {"a": "^1", "b": "^2"}}\n'}, 'dev manifest')
    _run(repo, 'git', 'push', '-q', 'origin', 'dev')
    _run(repo, 'git', 'checkout', '-q', 'master')
    with pytest.raises(RuntimeError, match='пересобрать'):
        commit_pr_env_sync(str(repo), 'master', 'dev', dry=True)


def test_markers_found(tmp_path):
    (tmp_path / 'a.lock').write_text('{\n<<<<<<< HEAD\n"x": 1,\n=======\n"x": 2,\n>>>>>>> origin/master\n}\n')
    (tmp_path / 'b.md').write_text('title\n=======\ntext with ======= inside\n')
    found = commit_pr_env_markers(str(tmp_path), ['a.lock', 'b.md', 'missing.txt'])
    assert [(p, n) for p, n, _ in found] == [('a.lock', 2), ('a.lock', 4), ('a.lock', 6)]
