"""Тесты `circleci_board` — офлайн: API подменён, сеть и gh не трогается.

Ценность доски целиком в решениях, их и проверяем: вердикт по статусам
workflow (spawned `build-n-deploy` не даёт закрыть цель рано), ранжирование
кодов выхода, цикл ожидания (строка на перемену, остановка на hold, таймаут),
пережидание 404 «Pipeline run not found» — гонки или отставания API в дни
инцидентов — и запасной источник статусов, GitHub-статусы коммита, когда
CircleCI API пайплайны не отдаёт.
"""
import itertools
import json
import time

import pytest

import circleci_.circleci_api as api
import circleci_.circleci_board as board
from circleci_.circleci_board import (circleci_board_exit, circleci_board_line,
                                      circleci_board_snapshot, circleci_board_state,
                                      circleci_board_targets, circleci_board_wait)


@pytest.fixture(autouse=True)
def _gh_unavailable(monkeypatch):
    """Запасной источник по умолчанию выключен: тесты офлайн, gh не дёргаем.
    Тестам фолбэка подменять приходится самому."""
    def boom(sha, repo='', repo_dir='.'):
        raise RuntimeError('gh в тесте не вызывается')

    monkeypatch.setattr(board, 'commit_status_checks', boom)


def _got(number: int = 687, sha: str = 'a1b2c3d4e5f6', **workflows) -> dict:
    """Пайплайн таким, каким его отдаёт `circleci_api_latest_jobs` (подмена API)."""
    return {'number': number, 'state': 'running', 'revision': sha,
            'workflows': {n: {'status': s, 'jobs': {}} for n, s in workflows.items()}}


def _wf404(url: str = 'https://circleci.com/api/v2/pipeline/p-1/workflow',
           age: float = 0.0, number: int = 687,
           revision: str = 'a1b2c3d4e5f6') -> Exception:
    """404 «Pipeline run not found», каким его поднимает `circleci_api_latest_jobs`:
    с карточкой пайплайна, живущего `age` секунд, — наличие карточки и отличает
    lag от отказа по чужому эндпоинту."""
    err = api.CircleCiNotFound(404, url, '{"message":"Pipeline run not found"}')
    err.pipeline = {'id': 'p-1', 'number': number, 'state': 'running',
                    'vcs': {'branch': 'dev', 'revision': revision},
                    'created_at': (time.time() - age)}
    return err


def _gh_states(**jobs) -> dict:
    """Ответ `commit_status_checks`: джобы под контекстом `ci/circleci: <джоба>`."""
    return {'sha': 'a1b2c3d4e5f6', 'state': 'pending', 'branch_head': '',
            'checks': {f'ci/circleci: {n}': {'state': s, 'target_url': ''}
                       for n, s in jobs.items()}}


def _raises(seq: list):
    """Подмена `circleci_api_latest_jobs` по очереди ответов; исключение — бросаем."""
    def fake(slug, branch):
        item = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(item, BaseException):
            raise item
        return item
    return fake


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


def test_targets_reject_slug_without_vcs_prefix(capsys):
    """Короткое имя вместо slug — явная ошибка с форматом и кодом 2, не 404 из API."""
    with pytest.raises(SystemExit) as stop:
        circleci_board_targets(['cashier-service-x:dev'])
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert 'cashier-service-x' in err and 'gh/<org>/<repo>' in err
    # vcs-префикс любого вида принимается, org не проверяется
    assert circleci_board_targets(['bb/org/app:dev']) == [('bb/org/app', 'dev')]
    assert circleci_board_targets(['gh-enterprise/gh.example/org/app:dev']) == \
        [('gh-enterprise/gh.example/org/app', 'dev')]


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


# ── ожидание: 404 workflow на пайплайне, которого API ещё не отдаёт ──

def test_wait_treats_fresh_pipeline_404_as_pending_then_recovers(monkeypatch, capsys):
    """404 на workflow свежего пайплайна — pending: следующий тик пробывается снова."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs',
                        _raises([_wf404(), _wf404(),
                                 _got(setup='success', **{'build-n-deploy': 'success'})]))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    emitted = []
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=100, interval=0, emit=emitted.append)
    assert not timed_out
    assert rows[0]['state'] == 'success' and circleci_board_exit(rows) == 0
    # pending-тик не печатается дважды, финал — отдельной строкой; заметка — одна
    assert len(emitted) == 2
    # pending называет пайплайн: не `empty` и не «нет пайплайнов», а lag-вердикт
    assert emitted[0]['state'] == board.CIRCLECI_BOARD_LAG
    assert emitted[0]['number'] == 687 and emitted[0]['sha'] == 'a1b2c3d'
    line = circleci_board_line(emitted[0])
    assert 'нет пайплайнов' not in line and '#687' in line and 'pending (CircleCI API lag)' in line
    err = capsys.readouterr().err
    assert 'CircleCI API lags' in err and 'status.circleci.com' in err
    assert err.count('CircleCI API lags') == 1


def test_wait_waits_out_incident_lag_until_timeout(monkeypatch, capsys):
    """Инцидент (25+ минут «Issues with loading pipeline data»): pending до timeout,
    не отказ и не заметка каждым тиком."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    clock = itertools.count(0, 3)  # тики по 3 сек: окно 5 сек переживаем дважды
    monkeypatch.setattr(time, 'monotonic', lambda: next(clock))
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=5, interval=0, emit=lambda row: None)
    assert timed_out and rows[0]['state'] == board.CIRCLECI_BOARD_LAG
    assert circleci_board_exit(rows) == 3
    assert capsys.readouterr().err.count('CircleCI API lags') == 1


def test_wait_workflow_404_of_old_pipeline_waits_too(monkeypatch):
    """Возраст пайплайна — не довод: инцидент «Issues with loading pipeline
    data» переживается часами, 404 с карточкой пайплайна ждём до timeout,
    а не выбрасываем на первом тике, проживи пайплайн хоть 25, хоть 50 минут."""
    calls = []

    def fake(slug, branch):
        calls.append(1)
        raise _wf404(age=7000)

    monkeypatch.setattr(board, 'circleci_api_latest_jobs', fake)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    clock = itertools.count(0, 3)
    monkeypatch.setattr(time, 'monotonic', lambda: next(clock))
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=5, interval=0, emit=lambda row: None)
    assert timed_out and len(calls) >= 2  # не один тик с трейсбэком, а цикл до окна
    assert rows[0]['state'] == board.CIRCLECI_BOARD_LAG
    assert circleci_board_exit(rows) == 3


def test_wait_other_404_raises_at_once(monkeypatch):
    """404 без карточки пайплайна (чужой эндпоинт, чужой slug) — не гонка: летит сразу."""
    err = api.CircleCiNotFound(404, 'https://circleci.com/api/v2/project/app/pipeline',
                               '{"message":"Found no pipelines for this user"}')
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([err]))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    with pytest.raises(api.CircleCiNotFound):
        circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                            timeout=100, interval=0, emit=lambda row: None)


def test_snapshot_without_wait_fresh_pipeline_404_is_pending(monkeypatch):
    """Одиночный снимок пережидать нечем, но lag-404 — не трейсбэк и не «нет
    пайплайнов»: строка называет пайплайн номером и sha с lag-вердиктом."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['state'] == board.CIRCLECI_BOARD_LAG
    assert rows[0]['number'] == 687 and rows[0]['sha'] == 'a1b2c3d'
    assert circleci_board_exit(rows) == 3
    line = circleci_board_line(rows[0])
    assert 'нет пайплайнов' not in line and '#687' in line and '[pending (CircleCI API lag)]' in line


def test_snapshot_without_wait_old_pipeline_404_is_pending(monkeypatch):
    """Возраст пайплайна не меняет сути: 404 с его карточкой — lag и в
    одиночном снимке, строка называет пайплайн, а не трейсбэк."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404(age=99999)]))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['state'] == board.CIRCLECI_BOARD_LAG and rows[0]['number'] == 687
    assert circleci_board_exit(rows) == 3


def test_snapshot_pipeline_with_empty_workflow_list_is_not_missing(monkeypatch):
    """Пайплайн читается, список workflow пуст — та же гонка без 404: pending,
    а не вердикт `empty` со строкой «нет пайплайнов» над существующим пайплайном."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', lambda slug, branch: _got())
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['state'] == board.CIRCLECI_BOARD_LAG and rows[0]['number'] == 687
    assert 'нет пайплайнов' not in circleci_board_line(rows[0])


# ── запасной источник: GitHub-статусы коммита ──

def test_gh_jobs_maps_only_circleci_contexts(monkeypatch):
    """Берутся только контексты `ci/circleci: <джоба>` — чужие check'и мимо;
    состояния GitHub переводятся на язык доски; gh зовётся по org/repo и полному sha."""
    seen = {}

    def fake(sha, repo='', repo_dir='.'):
        seen['call'] = (sha, repo)
        return {'sha': sha, 'state': 'pending', 'branch_head': '',
                'checks': {'ci/circleci: build': {'state': 'success', 'target_url': ''},
                           'ci/circleci: tests': {'state': 'pending', 'target_url': ''},
                           'ci/circleci: deploy': {'state': 'failure', 'target_url': ''},
                           'ci/circleci: odd': {'state': 'weird', 'target_url': ''},
                           'setup-app/check': {'state': 'success', 'target_url': ''}}}

    monkeypatch.setattr(board, 'commit_status_checks', fake)
    assert board.circleci_board_gh_jobs('gh/BlackrockM/app', 'a1b2c3d4e5f6') == {
        'build': 'success', 'tests': 'running', 'deploy': 'failed', 'odd': 'running'}
    assert seen['call'] == ('a1b2c3d4e5f6', 'BlackrockM/app')


def test_gh_jobs_absent_where_gh_does_not_apply():
    """Не GitHub (bitbucket) или пустой sha — запасного источника нет, gh не дёргается."""
    assert board.circleci_board_gh_jobs('bb/org/app', 'a1b2c3d4e5f6') == {}
    assert board.circleci_board_gh_jobs('gh/org/app', '') == {}


def test_lag_row_falls_back_to_github_statuses(monkeypatch):
    """CircleCI API молчит (404 workflow), gh-статусы живые: строка цели — по
    ним, а не `pending (CircleCI API lag)` впустую; пайплайн назван номером."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    monkeypatch.setattr(board, 'commit_status_checks', lambda *a, **kw:
                        _gh_states(build='pending', tests='pending', deploy='pending'))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['workflows'] == {'build': 'running', 'tests': 'running',
                                    'deploy': 'running'}
    assert rows[0]['state'] == 'running' and rows[0]['number'] == 687
    line = circleci_board_line(rows[0])
    assert 'build=running' in line and '#687' in line and 'нет пайплайнов' not in line


def test_gh_status_failure_is_target_failure(monkeypatch):
    """gh доложил провал джобы — цель `failed`, код выхода 4, а не lag до timeout."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    monkeypatch.setattr(board, 'commit_status_checks', lambda *a, **kw:
                        _gh_states(build='failure', tests='success', deploy='success'))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['state'] == 'failed' and circleci_board_exit(rows) == 4


def test_snapshot_empty_workflow_list_also_asks_github(monkeypatch):
    """И в гонке без 404 (пустой список workflow) запасной источник тот же."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', lambda slug, branch: _got())
    monkeypatch.setattr(board, 'commit_status_checks', lambda *a, **kw:
                        _gh_states(build='success'))
    rows = circleci_board_snapshot([('gh/BlackrockM/app', 'dev')])
    assert rows[0]['workflows'] == {'build': 'success'} and rows[0]['state'] == 'success'


def test_wait_finishes_on_github_statuses_without_circleci_recovery(monkeypatch):
    """Ждущее ожидание доводится до финала по gh-статусам, не дожидаясь, пока
    CircleCI API очнётся: pending → success, exit 0, ни одного трейсбэка."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    rounds = itertools.count(0, 2)  # по цели за круг; круг 0 — идёт, круг 2+ — success

    def fake(sha, repo='', repo_dir='.'):
        done = next(rounds) > 0
        return _gh_states(build='success', tests='success',
                          **{'deploy': 'success' if done else 'pending'})

    monkeypatch.setattr(board, 'commit_status_checks', fake)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    emitted = []
    rows, timed_out = circleci_board_wait([('gh/BlackrockM/app', 'dev')],
                                          timeout=100, interval=0, emit=emitted.append)
    assert not timed_out and rows[0]['state'] == 'success'
    assert circleci_board_exit(rows) == 0
    assert [r['state'] for r in emitted] == ['running', 'success']


# ── инцидент 2026-12-04 19:54: обе цели в lag, --wait, трейсбэк и ранний выход ──

def test_incident_cli_two_targets_waits_to_timeout_without_traceback(monkeypatch, capsys):
    """Тот самый прогон 2026-12-04 19:54: `--wait` по dev+staging, CircleCI API
    отдаёт 404 «Pipeline run not found» на workflow пайплайна #523, gh недоступен.
    Ни трейсбэка, ни «выхода сразу»: цели pending, цикл держит до timeout, rc 3."""
    def fake_jobs(slug, branch):
        raise _wf404(url=f'https://circleci.com/api/v2/pipeline/p-{branch}/workflow',
                     number=523, age=3600, revision='928350abcdef9')

    monkeypatch.setattr(board, 'circleci_api_latest_jobs', fake_jobs)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    clock = itertools.count(0, 7)
    monkeypatch.setattr(time, 'monotonic', lambda: next(clock))
    with pytest.raises(SystemExit) as stop:
        board._cli(['gh/BlackrockM/cashier-service-deposit:dev',
                    'gh/BlackrockM/cashier-service-deposit:staging',
                    '--wait', '--timeout', '10', '--interval', '0'])
    assert stop.value.code == 3  # не 1 с трейсбэком
    out = capsys.readouterr()
    assert 'Traceback' not in out.err and 'Pipeline run not found' not in out.err
    assert out.err.count('CircleCI API lags') == 2  # по разу на цель, не каждым тиком
    assert '928350a' in out.out and '#523' in out.out
    assert out.out.count('pending (CircleCI API lag)') == 2


def test_incident_cli_waits_and_exits_zero_via_github_statuses(monkeypatch, capsys):
    """Тот же прогон, но gh жив (как на инциденте и было): доска ждёт, ведёт
    цели по build/tests/deploy из GitHub-статусов и выходит 0, когда все
    джобы success, — не дождавшись, пока CircleCI API отдаст пайплайн."""
    def fake_jobs(slug, branch):
        raise _wf404(url=f'https://circleci.com/api/v2/pipeline/p-{branch}/workflow',
                     number=523, age=3600, revision='928350abcdef9')

    monkeypatch.setattr(board, 'circleci_api_latest_jobs', fake_jobs)
    calls = []

    def fake_gh(sha, repo='', repo_dir='.'):
        calls.append((sha, repo))
        done = len(calls) >= 3  # первый круг (обе цели) — ещё идёт, второй — success
        return _gh_states(build='success' if done else 'pending',
                          tests='success' if done else 'pending',
                          deploy='success' if done else 'pending')

    monkeypatch.setattr(board, 'commit_status_checks', fake_gh)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    with pytest.raises(SystemExit) as stop:
        board._cli(['gh/BlackrockM/cashier-service-deposit:dev',
                    'gh/BlackrockM/cashier-service-deposit:staging',
                    '--wait', '--interval', '0'])
    assert stop.value.code == 0
    out = capsys.readouterr()
    assert 'Traceback' not in out.err
    assert out.err.count('CircleCI API lags') == 2
    assert '#523' in out.out and '928350a' in out.out
    assert 'deploy=success' in out.out and 'build=success' in out.out
    assert all(s == '928350abcdef9' and r == 'BlackrockM/cashier-service-deposit'
               for s, r in calls)


# ── инцидент 2026-12-04 18:25: свежий пайплайн, workflow 404, первый снимок ──

def test_incident_wait_first_snapshot_no_traceback_no_no_pipelines(monkeypatch, capsys):
    """Ровно случай с выкладки: `--wait`, первый же снимок — workflow свежего
    пайплайна дают 404 «Pipeline run not found». Ни трейсбэка, ни «нет
    пайплайнов»: строка называет пайплайн #687 с вердиктом pending, rc 3,
    заметка про отставание API — одна строка в stderr."""
    monkeypatch.setattr(board, 'circleci_api_latest_jobs', _raises([_wf404()]))
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    clock = itertools.count(0, 5)  # один снимок: после первого проверка окна срабатывает
    monkeypatch.setattr(time, 'monotonic', lambda: next(clock))
    with pytest.raises(SystemExit) as stop:
        board._cli(['gh/BlackrockM/app:dev', '--wait', '--timeout', '3', '--interval', '0'])
    assert stop.value.code == 3
    out = capsys.readouterr()
    assert 'Traceback' not in out.err
    assert 'CircleCI API lags' in out.err and out.err.count('CircleCI API lags') == 1
    assert 'нет пайплайнов' not in out.out
    assert '#687' in out.out and 'a1b2c3d' in out.out and 'pending (CircleCI API lag)' in out.out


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


def test_cli_slug_without_prefix_rc2_without_touching_api(monkeypatch, capsys):
    """Тот же случай с коротким slug доходит до кода 2 без трейсбэка и без запроса к API."""
    def boom(slug, branch):
        raise AssertionError('API трогать не следовало')

    monkeypatch.setattr(board, 'circleci_api_latest_jobs', boom)
    with pytest.raises(SystemExit) as stop:
        board._cli(['cashier-service-x:dev', '--wait'])
    assert stop.value.code == 2
    assert 'gh/<org>/<repo>' in capsys.readouterr().err
