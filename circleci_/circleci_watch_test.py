"""Тесты `circleci_watch` — офлайн: API подменён очередью снимков, время — счётчиком.

Ценность probe — точный формат строки, на котором сторож ловит перемену: сначала
workflow, за ним его джобы, пустая ветка — `—`, порядок веток сохранён. Ценность
ожидания — в решениях: терминальным считают себя сами workflow (джобы — как есть),
чужая ревизия ждётся молча, пустые workflow это ещё не финал, а за `limit` —
`таймаут` даже на ветке без пайплайнов. Финал на том же тике, что и лимит, важнее
лимита: проверка финальности стоит раньше проверки срока.
"""
import pytest

import circleci_.circleci_watch as watch

_REV_A = 'a' * 40
_REV_B = 'b' * 40
_SLUG = 'gh/BlackrockM/app'


class _Clock:
    """Монотонное время по вызовам sleep: ждём квоту кругов, а не реальные секунды."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _job(name: str, status: str, number: int = 1) -> dict:
    return {name: {'status': status, 'job_number': number, 'id': name}}


def _pipe(number: int = 687, revision: str = _REV_A, workflows: dict | None = None) -> dict:
    """Снимок `circleci_api_latest_jobs`: {workflow: {'status', 'jobs': {...}}}."""
    return {'number': number, 'state': 'executed', 'revision': revision,
            'workflows': workflows if workflows is not None else {}}


def _clock(monkeypatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(watch, 'time', c)
    return c


def _poll(monkeypatch, results: list) -> list:
    """latest_jobs — очередь ответов по вызовам; последний ответ повторяется,
    чтобы ветка «зациклилась» на нём до лимита. Возвращает список (slug, branch)."""
    calls = []

    def fake(slug, branch):
        calls.append((slug, branch))
        return results.pop(0) if len(results) > 1 else (results[0] if results else {})

    monkeypatch.setattr(watch, 'circleci_api_latest_jobs', fake)
    return calls


# ————— probe: формат снимка —————

def test_probe_line_lists_workflow_then_its_jobs(monkeypatch):
    """Строка ровно та, на которой сторож ловит перемену регуляркой `name=(success|failed)`:
    workflow своим статусом, затем его джобы — по порядку словаря."""
    _poll(monkeypatch, [_pipe(workflows={
        'build-n-deploy': {'status': 'failed', 'jobs': {
            **_job('build', 'success', 1), **_job('deploy-dev', 'failed', 2)}}})])

    text = watch.circleci_watch_probe(_SLUG, ('dev',))

    assert text == 'dev#687 build-n-deploy=failed build=success deploy-dev=failed'


def test_probe_branch_without_pipelines_is_a_dash(monkeypatch):
    _poll(monkeypatch, [{}])

    assert watch.circleci_watch_probe(_SLUG, ('nov',)) == 'nov —'


def test_probe_keeps_branch_order_one_line_per_branch(monkeypatch):
    """Строк — по числу веток и в том же порядке: по ним читают глазами и сторожа."""
    results = [_pipe(number=687, workflows={'w': {'status': 'failed', 'jobs': {}}}),
               _pipe(number=685, workflows={'w': {'status': 'running', 'jobs': {}}})]
    _poll(monkeypatch, results)

    text = watch.circleci_watch_probe(_SLUG, ('dev', 'staging'))

    assert text.splitlines() == ['dev#687 w=failed', 'staging#685 w=running']


def test_probe_slug_falls_back_to_git_remote(monkeypatch):
    calls = _poll(monkeypatch, [{}])
    monkeypatch.setattr(watch, 'circleci_api_slug', lambda *a: 'gh/o/r')

    watch.circleci_watch_probe('', ('dev',))

    assert calls == [('gh/o/r', 'dev')]


# ————— branch: ожидания терминального состояния —————

def test_branch_final_on_first_look_returns_without_sleeping(monkeypatch):
    """Всё success уже на первом взгляде — без пауз; waited=0, status по workflow."""
    clock = _clock(monkeypatch)
    _poll(monkeypatch, [_pipe(workflows={
        'build-n-deploy': {'status': 'success', 'jobs': _job('deploy-dev', 'success')}})])

    got = watch.circleci_watch_branch(_SLUG, 'dev')

    assert got['status'] == 'success' and got['waited'] == 0
    assert clock.slept == []


def test_branch_not_all_final_keeps_sleeping_then_reports_failed(monkeypatch):
    """running-workflow — не финал, ждём; когда все стали финальными, но не все
    success (и `canceled` — тоже не success) — итог `failed`, пауза ровно одна."""
    clock = _clock(monkeypatch)
    _poll(monkeypatch, [
        _pipe(workflows={'w1': {'status': 'success', 'jobs': {}},
                         'w2': {'status': 'running', 'jobs': {}}}),
        _pipe(workflows={'w1': {'status': 'success', 'jobs': {}},
                         'w2': {'status': 'canceled', 'jobs': {}}}),
    ])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=30)

    assert clock.slept == [30] and got['waited'] == 30
    assert got['status'] == 'failed'


def test_branch_foreign_revision_is_waited_silently(monkeypatch):
    """Чужой revision финален — но ждём именно свой: молча пропускаем его,
    возвращаем пайплайн своей ревизии."""
    _clock(monkeypatch)
    _poll(monkeypatch, [
        _pipe(number=686, revision=_REV_B, workflows={'w': {'status': 'failed', 'jobs': {}}}),
        _pipe(number=687, revision=_REV_A, workflows={'w': {'status': 'success', 'jobs': {}}}),
    ])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=10, expect_sha='aaaa')

    assert got['number'] == 687 and got['status'] == 'success'


def test_branch_workflows_not_upyet_are_not_final(monkeypatch):
    """404-гонка: пайплайн есть, workflow ещё не читаются (пустой dict) — это не финал."""
    clock = _clock(monkeypatch)
    _poll(monkeypatch, [
        _pipe(workflows={}),
        _pipe(workflows={'w': {'status': 'success', 'jobs': {}}}),
    ])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=30)

    assert clock.slept == [30] and got['status'] == 'success'


def test_branch_timeout_after_limit_keeps_last_snapshot(monkeypatch):
    """За `limit` — статус `таймаут`, последний снимок сохраняется, а не теряется."""
    _clock(monkeypatch)
    _poll(monkeypatch, [_pipe(workflows={'w': {'status': 'running', 'jobs': {}}})])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=600, limit=1200)

    assert got['status'] == 'таймаут' and got['waited'] == 1200
    assert got['number'] == 687  # последний снимок дожил до возврата


def test_branch_without_pipelines_times_out_without_raising(monkeypatch):
    """Ветка вообще без пайплайнов (`{}`) — тот же `таймаут`, без KeyError на revision."""
    _clock(monkeypatch)
    _poll(monkeypatch, [{}])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=600, limit=600)

    assert got == {'waited': 600, 'status': 'таймаут'}


def test_branch_final_on_the_limit_tick_wins_over_timeout(monkeypatch):
    """Финал на тике, когда срок как раз вышел, — финал: проверку финальности
    смотрят раньше срока, иначе свежий результат прощается зря."""
    _clock(monkeypatch)
    _poll(monkeypatch, [
        _pipe(workflows={'w': {'status': 'running', 'jobs': {}}}),
        _pipe(workflows={'w': {'status': 'success', 'jobs': {}}}),
    ])

    got = watch.circleci_watch_branch(_SLUG, 'dev', every=100, limit=100)

    assert got['status'] == 'success' and got['waited'] == 100


# ————— CLI: коды возврата —————

def test_cli_probe_exit_code_per_status(monkeypatch, capsys):
    """0 — всё success, 4 — есть failed/errored, 3 — ещё идёт; текст снимка печатается."""
    cases = [('dev#1 w=success', 0), ('dev#1 w=failed', 4), ('dev#1 w=errored', 4),
             ('dev#1 w=running', 3), ('dev#1 w=on_hold', 3), ('dev#1 w=queued', 3),
             ('dev —', 0)]
    for text, code in cases:
        monkeypatch.setattr(watch, 'circleci_watch_probe', lambda *a, **k: text)

        with pytest.raises(SystemExit) as gone:
            watch._cli(['--probe'])

        assert gone.value.code == code, text
        assert text in capsys.readouterr().out


def test_cli_wait_prints_breakdown_and_exits_by_status(monkeypatch, capsys):
    """Ждать до финала: шапка с номером/ревизией, разбор по workflow и джобам;
    success — 0, failed — 4."""
    got = {'number': 687, 'status': 'failed', 'waited': 120, 'revision': _REV_A,
           'workflows': {'build-n-deploy': {'status': 'failed',
                                           'jobs': _job('deploy-dev', 'failed', 12)}}}
    monkeypatch.setattr(watch, 'circleci_watch_branch', lambda *a, **k: got)

    with pytest.raises(SystemExit) as gone:
        watch._cli(['--branch', 'dev'])

    assert gone.value.code == 4
    out = capsys.readouterr().out
    assert 'пайплайн #687 failed (120с) rev aaaaaaa' in out
    assert 'build-n-deploy: failed' in out and 'deploy-dev: failed #12' in out
