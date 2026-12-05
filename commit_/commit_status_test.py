"""Тесты `commit_status`: чем ответил CI на коммит — без gh и без сети.

`subprocess.run` подменён: ответы gh и git заготовлены, но решения — слияние
status-ов с check-runs, разбор remote, сверка с головой и коды выхода CLI —
модуля.
"""
import subprocess
from collections import namedtuple

import pytest

from commit_ import commit_status as m

Done = namedtuple('Done', 'returncode stdout stderr')


def _fake(monkeypatch, stdout=''):
    """Подмена команд: любая команда печатает заготовленный stdout."""
    def run(argv, **kw):
        return Done(0, stdout, '')
    monkeypatch.setattr(m.subprocess, 'run', run)


def test_repo_path_forms(monkeypatch):
    """`org/repo` из ssh- и https-remote github.com; чужой хост — RuntimeError."""
    for url, want in [('git@github.com:org/repo.git', '/org/repo'),
                      ('https://github.com/org/repo.git', '/org/repo'),
                      ('https://github.com/org/repo/', '/org/repo')]:
        _fake(monkeypatch, url + '\n')
        assert m._repo_path('.') == want, url
    _fake(monkeypatch, 'https://gitlab.com/o/r.git\n')
    with pytest.raises(RuntimeError, match='github.com'):
        m._repo_path('.')


def test_gh_missing_raises_clearly(monkeypatch):
    """gh в системе нет — RuntimeError «gh не установлен», а не traceback."""
    def run(argv, **kw):
        raise FileNotFoundError('gh')
    monkeypatch.setattr(m.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='gh не установлен'):
        m.commit_status_checks('abc', repo='o/r')


def test_gh_error_wrapped_with_stderr(monkeypatch):
    """gh api ошибся — RuntimeError с хвостом stderr."""
    def run(argv, **kw):
        raise subprocess.CalledProcessError(1, argv, stderr=b'HTTP 422 too large')
    monkeypatch.setattr(m.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='HTTP 422'):
        m.commit_status_checks('abc', repo='o/r')


def _status_payload(state='failure'):
    return {'sha': 'full_sha', 'state': state,
            'statuses': [{'context': 'ci/legacy', 'state': 'success',
                         'target_url': 'u1'}]}


def test_checks_merges_status_and_check_runs(monkeypatch):
    """Два источника вместе: старый статус, упавший check-run и бегущий без conclusion."""
    def gh(path):
        assert path.startswith('repos/o/r/commits/full_sha')
        if path.endswith('/status'):
            return _status_payload()
        return {'check_runs': [
            {'name': 'build-dev', 'status': 'completed', 'conclusion': 'failure',
             'html_url': 'h1'},
            {'name': 'setup', 'status': 'IN_PROGRESS', 'conclusion': None}]}
    monkeypatch.setattr(m, '_gh', gh)
    got = m.commit_status_checks('full_sha', repo='o/r')
    assert got['state'] == 'failure' and got['sha'] == 'full_sha'
    assert got['checks'] == {'ci/legacy': {'state': 'success', 'target_url': 'u1'},
                             'build-dev': {'state': 'failure', 'target_url': 'h1'},
                             'setup': {'state': 'in_progress', 'target_url': ''}}
    assert got['branch_head'] == ''


def test_check_run_overrides_same_context(monkeypatch):
    """Check-run с тем же именем перекрывает старый статус — свежее заявление важнее."""
    def gh(path):
        if path.endswith('/status'):
            return {'sha': 's', 'state': 'success',
                    'statuses': [{'context': 'build', 'state': 'success',
                                  'target_url': 'old'}]}
        return {'check_runs': [{'name': 'build', 'status': 'completed',
                                'conclusion': 'success'}]}
    monkeypatch.setattr(m, '_gh', gh)
    assert m.commit_status_checks('s', repo='o/r')['checks'] == \
        {'build': {'state': 'success', 'target_url': ''}}


def test_check_runs_absence_is_tolerated(monkeypatch):
    """check-runs нет (древний enterprise) — одного статуса хватает, не падение."""
    def gh(path):
        if path.endswith('/check-runs'):
            raise RuntimeError('gh api: 404')
        return {'sha': 's', 'statuses': [{'context': 'ci', 'state': 'pending'}]}
    monkeypatch.setattr(m, '_gh', gh)
    got = m.commit_status_checks('s', repo='o/r')
    assert got['state'] == 'pending'
    assert got['checks'] == {'ci': {'state': 'pending', 'target_url': ''}}


def _ls(monkeypatch, out='', fail=False):
    def run(argv, **kw):
        assert argv[:2] == ['git', '-C'] and 'ls-remote' in argv
        if fail:
            raise subprocess.CalledProcessError(128, argv, stderr=b'nope')
        return Done(0, out, '')
    monkeypatch.setattr(m.subprocess, 'run', run)


def test_is_head_prefix_and_mismatch(monkeypatch):
    """Свежесть прогона: полный sha и префикс — да, другой sha и пустой ответ — нет."""
    _ls(monkeypatch, 'a' * 40 + '\trefs/heads/main\n')
    assert m.commit_status_is_head('a' * 40, 'main') is True
    assert m.commit_status_is_head('aaa', 'main') is True
    assert m.commit_status_is_head('b' * 40, 'main') is False
    _ls(monkeypatch, '')
    assert m.commit_status_is_head('a' * 40, 'ghost') is False


def test_is_head_failure_raises(monkeypatch):
    """ls-remote упал — RuntimeError с веткой, а не молчаливое «не голова»."""
    _ls(monkeypatch, fail=True)
    with pytest.raises(RuntimeError, match='ls-remote main'):
        m.commit_status_is_head('a' * 40, 'main')


@pytest.mark.parametrize('state, code', [('success', 0), ('pending', 3),
                                         ('failure', 4)])
def test_cli_exit_code_by_state(state, code, monkeypatch, capsys):
    """Коды CLI: success 0, pending 3, всё остальное 4; в выводе sha и чеки."""
    monkeypatch.setattr(m, 'commit_status_checks', lambda sha, repo='': {
        'sha': sha, 'state': state, 'branch_head': '',
        'checks': {'ci': {'state': state, 'target_url': ''}}})
    with pytest.raises(SystemExit) as bad:
        m._cli(['deadbeef'])
    assert bad.value.code == code
    out = capsys.readouterr().out
    assert f'deadbee: {state}' in out and f'  ci: {state}' in out


def test_cli_head_resolves_through_git(monkeypatch, capsys):
    """sha по умолчанию HEAD — берётся из git rev-parse до запроса к gh."""
    monkeypatch.setattr(m.subprocess, 'run',
                        lambda argv, **kw: Done(0, 'f' * 40 + '\n', ''))
    monkeypatch.setattr(m, 'commit_status_checks', lambda sha, repo='': {
        'sha': sha, 'state': 'success', 'branch_head': '', 'checks': {}})
    with pytest.raises(SystemExit) as bad:
        m._cli([])
    assert bad.value.code == 0
    assert 'fffffff: success' in capsys.readouterr().out
