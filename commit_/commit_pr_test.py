"""Тесты `commit_pr`: куда уехали коммиты ветки — офлайн.

git водит по локальному репозиторию в tmp_path, `gh` подменён: `subprocess.run`
перехватывается по argv[0], JSON ответов hand-made; сети тест не трогает.
"""
import json
import subprocess
from collections import namedtuple

import pytest

from commit_ import commit_pr as m

Done = namedtuple('Done', 'returncode stdout stderr')
_real_run = subprocess.run


def _git(cwd, *argv):
    got = _real_run(['git', *argv], cwd=str(cwd), capture_output=True, text=True)
    assert got.returncode == 0, (argv, got.stderr)
    return got.stdout.strip()


def _commit(work, name: str, msg: str) -> str:
    (work / name).write_text(f'{name} content\n')
    _git(work, 'add', '-A')
    _git(work, 'commit', '-qm', msg)
    return _git(work, 'rev-parse', 'HEAD')


@pytest.fixture
def repo(tmp_path):
    """origin + клон: `master` с базой, `dev` с двумя коммитами; обе ветки запушены."""
    origin, work = tmp_path / 'origin.git', tmp_path / 'work'
    _git(tmp_path, 'init', '-q', '--bare', '-b', 'master', str(origin))
    _git(tmp_path, 'clone', '-q', str(origin), str(work))
    _git(work, 'config', 'user.email', 't@t')
    _git(work, 'config', 'user.name', 't')
    _commit(work, 'base.txt', 'init: база')
    _git(work, 'push', '-q', 'origin', 'master')
    _git(work, 'checkout', '-qb', 'dev')
    sha1 = _commit(work, 'a.txt', 'dev_: первая правка модуля')
    sha2 = _commit(work, 'b.txt', 'dev_: вторая правка тоже')
    _git(work, 'push', '-qu', 'origin', 'dev')
    return {'work': work, 'sha1': sha1, 'sha2': sha2}


def _gh(monkeypatch, prs=None, fail=False, junk=False):
    """Подмена gh: git-команды уходят по-настоящему, gh отвечает заготовкой."""
    def run(argv, **kw):
        if argv[0] == 'gh':
            if fail:
                return Done(1, '', 'gh: auth needed')
            if junk:
                return Done(0, 'boom, not json', '')
            return Done(0, json.dumps(prs if prs is not None else []), '')
        return _real_run(argv, **kw)
    monkeypatch.setattr(m.subprocess, 'run', run)


def _pr(number=7, state='OPEN', head='', branch='dev', merged=None):
    return {'number': number, 'title': 'Ветка dev', 'state': state,
            'headRefName': branch, 'headRefOid': head, 'mergedAt': merged}


def test_commits_in_open_pr(repo, monkeypatch):
    """Открытый PR с головой dev покрывает оба коммита; осиротевших нет."""
    _gh(monkeypatch, [_pr(head=repo['sha2'])])
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    assert view['branch'] == 'dev'
    assert [c['where'] for c in view['commits']] == ['в открытом PR #7'] * 2
    assert view['orphan'] is False


def test_merged_head_covers_old_commit_only(repo, monkeypatch):
    """PR слился на первом коммите: второй после его головы — осиротел."""
    _gh(monkeypatch, [_pr(state='MERGED', head=repo['sha1'],
                          merged='2026-01-02T03:04:05Z')])
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    where = {c['sha']: c['where'] for c in view['commits']}
    assert where[_git(repo['work'], 'rev-parse', '--short', repo['sha1'])] == \
        'в слитом PR #7, база ещё не подтянута'
    assert 'ОСИРОТЕЛ' in where[_git(repo['work'], 'rev-parse', '--short', repo['sha2'])]
    assert view['orphan'] is True


def test_open_pr_wins_over_merged_cover(repo, monkeypatch):
    """Коммит накрыт и старым слитым, и открытым PR — показывается открытый."""
    _gh(monkeypatch, [_pr(7, 'MERGED', repo['sha1'], merged='2026-01-02T03:04:05Z'),
                      _pr(9, 'OPEN', repo['sha2'])])
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    assert [c['where'] for c in view['commits']] == ['в открытом PR #9'] * 2


def test_prs_of_other_branch_are_ignored(repo, monkeypatch):
    """PR чужой ветки не в счёт: свои коммиты без своего PR — осиротели."""
    _gh(monkeypatch, [_pr(head=repo['sha2'], branch='other')])
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    assert view['prs'] == [] and view['orphan'] is True


def test_pr_without_head_oid_covers_nothing(repo, monkeypatch):
    """Пустая голова PR — сверить нечем: коммит не покрыт, а не «входит»."""
    _gh(monkeypatch, [_pr(head='')])
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    assert view['orphan'] is True


def test_gh_absent_means_all_orphan(repo, monkeypatch):
    """gh недоступен — не падение, а честное «ни в одном PR» на все коммиты."""
    _gh(monkeypatch, fail=True)
    view = m.commit_pr_view(base='master', root=str(repo['work']))
    assert view['orphan'] is True and len(view['commits']) == 2


def test_gh_answer_not_json_raises(repo, monkeypatch):
    """Ответ gh не JSON — RuntimeError с хвостом ответа, а не тихий пустой список."""
    _gh(monkeypatch, junk=True)
    with pytest.raises(RuntimeError, match='не JSON'):
        m.commit_pr_view(base='master', root=str(repo['work']))


def test_default_base_is_origin_master(repo, monkeypatch):
    """База по умолчанию — первая найденная, `origin/master`."""
    _gh(monkeypatch, [])
    view = m.commit_pr_view(root=str(repo['work']))
    assert view['base'] == 'origin/master' and view['branch'] == 'dev'


def test_format_words(repo):
    """Исход словами: счётчики, строка PR с датой закрытия, предупреждение про сирот."""
    view = {'branch': 'dev', 'base': 'origin/master',
            'commits': [{'sha': 'aaa1111', 'subject': 'dev_: правка',
                         'where': 'в открытом PR #7'}],
            'prs': [_pr(merged='2026-01-02T03:04:05Z')], 'orphan': True}
    text = m.commit_pr_format(view)
    assert 'не доехало коммитов 1' in text and 'PR ветки: 1' in text
    assert '  aaa1111  в открытом PR #7: dev_: правка' in text
    assert '· PR #7 «Ветка dev» — open, закрыт 2026-01-02' in text
    assert '⚠ часть коммитов не доедет' in text
    assert 'PR ветки: нет' in m.commit_pr_format({**view, 'prs': [], 'orphan': False})


def test_create_without_orphans_raises():
    """Осиротевших нет — заводить нечего, RuntimeError прямо."""
    view = {'branch': 'dev', 'base': 'origin/master',
            'commits': [{'sha': 'a', 'subject': 's', 'where': 'в открытом PR #1'}]}
    with pytest.raises(RuntimeError, match='нечего везти'):
        m.commit_pr_create(view, root='.')


def _orphans():
    return {'branch': 'dev', 'base': 'origin/master',
            'commits': [{'sha': 'new1111', 'subject': 'dev_: новая',
                         'where': 'ни в одном PR ветки — ОСИРОТЕЛ'},
                        {'sha': 'old2222', 'subject': 'dev_: старая',
                         'where': 'ни в одном PR ветки — ОСИРОТЕЛ'}]}


def test_create_builds_pr_from_orphans(monkeypatch):
    """Второй PR: тело — список осиротевших с телами их сообщений, base без origin/."""
    calls = []

    def run(argv, root='', code=False, allow_fail=False):
        calls.append(list(argv))
        if argv[0] == 'gh':
            return 'https://github.com/o/r/pull/9\n'
        if '--format=%s' in argv:
            return 'dev_: старая правка\n'
        if '--format=%b' in argv:
            return 'почему: база ушла\n'
        return ''
    monkeypatch.setattr(m, '_run', run)

    got = m.commit_pr_create(_orphans(), root='.')
    assert got == {'url': 'https://github.com/o/r/pull/9'}
    gh = next(c for c in calls if c[0] == 'gh')
    assert gh[gh.index('--head') + 1] == 'dev'
    assert gh[gh.index('--base') + 1] == 'master'
    body = gh[gh.index('--body') + 1]
    assert '- new1111: dev_: новая' in body and '  почему: база ушла' in body


@pytest.mark.xfail(strict=True, reason='BUG: commit_pr_create передаёт gh --title '
                       'subject с хвостовым переводом строки — _git не.strip() stdout')
def test_create_title_is_clean_subject(monkeypatch):
    """Заголовок PR — subject без хвостового перевода строки."""
    calls = []

    def run(argv, root='', code=False, allow_fail=False):
        calls.append(list(argv))
        if argv[0] == 'gh':
            return 'https://github.com/o/r/pull/9\n'
        return 'dev_: старая правка\n' if '--format=%s' in argv else ''
    monkeypatch.setattr(m, '_run', run)

    m.commit_pr_create(_orphans(), root='.')
    gh = next(c for c in calls if c[0] == 'gh')
    assert gh[gh.index('--title') + 1] == 'dev_: старая правка'
