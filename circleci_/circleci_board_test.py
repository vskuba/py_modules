"""Тесты `circleci_board` — офлайн: API подменён, сеть не трогается.

Ценность доски целиком в трёх решениях, их и проверяем: вердикт по статусам
workflow (spawned `build-n-deploy` не даёт закрыть цель рано), ранжирование
кодов выхода и цикл ожидания (строка на перемену, остановка на hold,
таймаут).
"""
import json
import time

import pytest

import circleci_.circleci_board as board
from circleci_.circleci_board import (circleci_board_exit, circleci_board_line,
                                      circleci_board_snapshot, circleci_board_state,
                                      circleci_board_targets, circleci_board_wait)


def _got(number: int = 687, sha: str = 'a1b2c3d4e5f6', **workflows) -> dict:
    """Пайплайн таким, каким его отдаёт `circleci_api_latest_jobs` (подмена API)."""
    return {'number': number, 'state': 'running', 'revision': sha,
            'workflows': {n: {'status': s, 'jobs': {}} for n, s in workflows.items()}}


def _row(**over) -> dict:
    row = {'slug': 'gh/BlackrockM/app', 'branch': 'dev', 'number': 687,
           'sha': 'a1b2c3d', 'workflows': {'setup': 'success'}, 'state': 'success'}
    return {**row, **over}


# ── вердикт по workflow ──

def test_state_success_needs_every_workflow_success():
    assert circleci_board_state({'setup': 'success', 'build-n-deploy': 'success'}) == 'success'
    assert circleci_board_state({'setup': 'success', 'build-n-deploy': 'hold'}) == 'hold'


def test_state_spawned_workflow_keeps_target_running():
    # `setup` порождает `build-n-deploy` в том же пайплайне: setup=success сам по себе — не итог
    assert circleci_board_state({'setup': 'success', 'build-n-deploy': 'running'}) == 'running'
    assert circleci_board_state({'setup': 'success', 'build-n-deploy': 'queued'}) == 'running'


def test_state_failed_only_after_all_final():
    assert circleci_board_state({'setup': 'success', 'build-n-deploy': 'failed'}) == 'failed'
    assert circleci_board_state({'a': 'errored', 'b': 'hold'}) == 'failed'
    assert circleci_board_state({'a': 'not_run', 'b': 'success'}) == 'failed'
    # провал при незавершённом соседе — ещё не вердикт
    assert circleci_board_state({'a': 'failed', 'b': 'queued'}) == 'running'


def test_state_empty_without_workflows():
    assert circleci_board_state({}) == 'empty'


# ── коды выхода ──

def test_exit_zero_when_all_success():
    assert circleci_board_exit([_row(), _row(branch='staging')]) == 0


def test_exit_four_failed_outranks_waiting():
    assert circleci_board_exit([_row(), _row(branch='staging', state='failed')]) == 4
    assert circleci_board_exit([_row(state='failed'), _row(branch='staging', state='running')]) == 4


def test_exit_three_while_something_runs_or_empty():
    assert circleci_board_exit([_row(), _row(branch='staging', state='running')]) == 3
    assert circleci_board_exit([_row(state='empty')]) == 3


def test_exit_five_when_someone_waits_approval():
    assert circleci_board_exit([_row(), _row(branch='staging', state='hold')]) == 5


# ── снимок и формат строки ──

def test_snapshot_shows_on_hold_as_hold(monkeypatch):
    monkeypatch.setattr(board, 'circleci_api_latest_jobs',
                        lambda slug, branch: _got(setup='success', **{'build-n-deploy': 'on_hold'}))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['workflows']['build-n-deploy'] == 'hold'
    assert rows[0]['state'] == 'hold'
    assert rows[0]['sha'] == 'a1b2c3d'
    line = circleci_board_line(rows[0])
    assert 'build-n-deploy=hold' in line and 'on_hold' not in line
    assert '#687' in line and '[hold]' in line


def test_snapshot_branch_without_pipelines(monkeypatch):
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', lambda slug, branch: {})
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'nov')])
    assert rows[0]['state'] == 'empty'
    assert '—' in circleci_board_line(rows[0])


# ── цели ──

def test_targets_from_args_and_cross_product():
    assert circleci_board_targets(['gh/org/app:dev']) == [('gh/org/app', 'dev')]
    assert circleci_board_targets([], repos='app,other', branches='dev,staging') == [
        ('gh/BlackrockM/app', 'dev'), ('gh/BlackrockM/app', 'staging'),
        ('gh/BlackrockM/other', 'dev'), ('gh/BlackrockM/other', 'staging')]
    # реп с слэшем — уже org/repo, префикс не сдваивается
    assert circleci_board_targets([], repos='other-org/app', branches='dev') == \
        [('gh/other-org/app', 'dev')]


def test_targets_reject_without_branch():
    with pytest.raises(SystemExit):
        circleci_board_targets(['gh/org/app'])
    with pytest.raises(SystemExit):
        circleci_board_targets([], repos='app')


# ── ожидание ──

def test_wait_prints_each_change_and_returns_final(monkeypatch):
    seq = [_got(setup='running'),
           _got(setup='success', **{'build-n-deploy': 'running'}),
           _got(setup='success', **{'build-n-deploy': 'success'})]
    it = iter(seq)
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', lambda slug, branch: next(it))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    emitted = []
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=100, interval=0, emit=emitted.append)
    assert not timed_out
    assert rows[0]['state'] == 'success' and circleci_board_exit(rows) == 0
    # первый снимок + две перемены, дублей нет
    assert len(emitted) == 3


def test_wait_stops_on_hold_and_quiets_without_changes(monkeypatch):
    monkeypatch.setattr(board, 'circleci_api_latest_jobs',
                        lambda slug, branch: _got(setup='success', **{'build-n-deploy': 'on_hold'}))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    emitted = []
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=0, interval=0, emit=emitted.append)
    assert not timed_out and rows[0]['state'] == 'hold'
    assert len(emitted) == 1  # неизменный снимок печатается один раз


def test_wait_timeout_reports_not_final(monkeypatch):
    monkeypatch.setattr(board, 'circleci_api_latest_jobs',
                        lambda slug, branch: _got(setup='success', **{'build-n-deploy': 'running'}))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=0, interval=0, emit=lambda row: None)
    assert timed_out and circleci_board_exit(rows) == 3


# ── CLI ──

def test_cli_json_row_and_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(board, 'circleci_api_latest_jobs',
                        lambda slug, branch: _got(setup='success', **{'build-n-deploy': 'failed'}))
    with pytest.raises(SystemExit) as stop:
        board._cli(['gh/BlackrockM/app:dev', '--json'])
    assert stop.value.code == 4
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]['workflows'] == {'setup': 'success', 'build-n-deploy': 'failed'}


def test_cli_needs_targets(monkeypatch):
    with pytest.raises(SystemExit):
        board._cli([])
