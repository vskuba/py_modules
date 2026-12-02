"""Тесты `circleci_release` — офлайн: `git` и API подменены, реального репозитория и сети нет.

Ценность тега — порядок: `fetch` до разбора sha (иначе `git tag -a <tag> <sha>`
на clone без свежих объектов падает `fatal: bad object type`). Ценность трассы —
три решения: порядок строк по времени старта с уходом безвременных джоб в
конец, дочитывание времён из карточки джобы (в списке джоб их часто нет) и то,
что джоба без `started_at` — queued или зажавшийся на approvals `hold-prod` —
не роняет разбор. Плюс формат итога: к `RESULT=` ключи только добавляются.
"""
import pytest

import circleci_.circleci_release as release

_SHA = 'a' * 40
_SLUG = 'gh/BlackrockM/app'
_PIPE = 687


def _job(name: str, status: str = 'success', start: str = '', stop: str = '',
         number: int = 0, **over) -> dict:
    """Карточка джобы из `circleci_api_jobs`; времени нет — ключа нет, как в API."""
    job = {'name': name, 'status': status, 'job_number': number, 'id': name}
    if start:
        job['started_at'] = start
    if stop:
        job['stopped_at'] = stop
    return {**job, **over}


def _api(monkeypatch, jobs: dict, cards: dict | None = None,
         fetched: list | None = None) -> list:
    """API трассы подменён: `jobs` — {workflow: [джобы]}, `cards` — карточки джоб по uuid.

    Джобе, карточки которой нет в `cards`, эндпоинт отвечает 404 — так же, как
    недоступная карточка в жизни. Возвращает список вызовов за карточками.
    """
    calls = fetched if fetched is not None else []
    cards = cards or {}

    def pipeline(slug, branch='', number=0):
        return {'id': 'pipe-1', 'number': int(number or _PIPE)}

    def card(job_id: str) -> dict:
        calls.append(job_id)
        if job_id not in cards:
            raise RuntimeError(f'404 jobs/{job_id}: Invalid ID.')
        return cards[job_id]

    monkeypatch.setattr(release, 'circleci_api_pipeline', pipeline)
    monkeypatch.setattr(release, 'circleci_api_workflows',
                        lambda pid: [{'id': name, 'name': name, 'status': 'success'}
                                     for name in jobs])
    monkeypatch.setattr(release, 'circleci_api_jobs', lambda wid: jobs[wid])
    monkeypatch.setattr(release, 'circleci_api_job', card)
    return calls


def _lines(rows: list) -> list:
    return [release.circleci_release_timeline_line(r) for r in rows]


# ── тег: порядок git-команд ──

def _fake_run(calls, refs):
    """`_run` как origin из одного ответа: ls-remote отдаёт `refs`, прочее — пусто."""
    def run(argv):
        calls.append(argv)
        if 'ls-remote' in argv:
            return ''.join(f'{sha}\t{ref}\n' for ref, sha in refs.items())
        return ''
    return run


def test_release_tag_fetches_before_resolving_sha(monkeypatch):
    """Первая команда — `git fetch origin --tags`; метка идёт на sha из свежего ls-remote."""
    calls = []
    monkeypatch.setattr(release, '_run',
                        _fake_run(calls, {'refs/heads/master': _SHA, 'refs/tags/v3.7.41': 'b' * 40}))

    got = release.circleci_release_tag('/repo', tag='v3.7.42')

    assert calls[0] == ['git', '-C', '/repo', 'fetch', 'origin', '--tags', '--quiet']
    assert ['git', '-C', '/repo', 'tag', '-a', 'v3.7.42', _SHA, '-m', 'v3.7.42'] in calls
    assert ['git', '-C', '/repo', 'push', 'origin', 'v3.7.42'] in calls
    assert got == {'tag': 'v3.7.42', 'sha': _SHA}


def test_release_tag_unknown_sha_raises_after_fetch(monkeypatch):
    """Рефа нет даже после fetch — RuntimeError прямо говорит про неизвестный sha."""
    calls = []
    monkeypatch.setattr(release, '_run', _fake_run(calls, {'refs/heads/main': _SHA}))

    with pytest.raises(RuntimeError, match='sha рефа .* неизвестна'):
        release.circleci_release_tag('/repo', tag='v3.7.42', ref='refs/heads/release')

    assert 'fetch' in calls[0]
    assert not any('tag' == argv[3] for argv in calls)  # метку не ставили


def test_release_tag_existing_tag_raises_without_tagging(monkeypatch):
    """Тег уже на origin — ошибка до fetch-лишних действий с меткой."""
    calls = []
    monkeypatch.setattr(release, '_run',
                        _fake_run(calls, {'refs/heads/master': _SHA, 'refs/tags/v3.7.42': 'b' * 40}))

    with pytest.raises(RuntimeError, match='уже на origin'):
        release.circleci_release_tag('/repo', tag='v3.7.42')

    assert not any('tag' == argv[3] for argv in calls)


# ── трасса ──

def test_timeline_orders_jobs_by_start_over_workflows(monkeypatch):
    """Строки по времени старта, а не по порядку workflow; безвременные — в конец."""
    _api(monkeypatch, {
        'setup': [_job('setup', start='2026-11-18T09:30:00Z', stop='2026-11-18T09:30:41Z',
                       number=1)],
        'build-n-deploy': [
            _job('deploy-prod', start='2026-11-18T09:41:15Z', stop='2026-11-18T09:45:02Z',
                 number=4),
            _job('hold-prod', start='2026-11-18T09:32:14Z', stop='2026-11-18T09:41:12Z'),
            _job('tests', status='queued'),
        ],
    })

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    assert [r['name'] for r in rows] == ['setup', 'hold-prod', 'deploy-prod', 'tests']
    assert _lines(rows) == [
        'setup success 2026-11-18T09:30:00Z..2026-11-18T09:30:41Z (41s)',
        'hold-prod success 2026-11-18T09:32:14Z..2026-11-18T09:41:12Z (8m58s)',
        'deploy-prod success 2026-11-18T09:41:15Z..2026-11-18T09:45:02Z (3m47s)',
        'tests queued -..- (-)',
    ]
    # длительность длиннее часа — часами, минуты двумя цифрами
    assert release._dur_text(7384) == '2h03m'


def test_timeline_milliseconds_and_offset_normalized_to_utc(monkeypatch):
    """Дробные секунды и смещение: в строке один формат UTC, порядок не ломается."""
    _api(monkeypatch, {'wf': [
        _job('build', start='2026-11-18T09:31:02.417Z', stop='2026-11-18T09:32:11.900Z'),
        _job('late', start='2026-11-18T12:32:12+03:00', stop='2026-11-18T09:33:12Z'),
    ]})

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    assert [r['name'] for r in rows] == ['build', 'late']
    assert rows[0]['started_at'] == '2026-11-18T09:31:02Z'
    assert rows[0]['seconds'] == 69  # 1m08s, а не 1m09s от округления вверх
    assert rows[1]['started_at'] == '2026-11-18T09:32:12Z'


def test_timeline_jobs_without_start_do_not_crash(monkeypatch):
    """Queued и зажавшийся на approvals hold без времён — строка с `-`, карточку не зовём."""
    calls = _api(monkeypatch, {'wf': [
        _job('build', status='success', start='2026-11-18T09:31:02Z',
             stop='2026-11-18T09:36:02Z', number=2),
        _job('hold-prod', status='blocked', number=0),
        _job('deploy-prod', status='not_run', number=0),
    ]})

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    # хвост без старта сортируется по имени: порядок строк от ответа API не зависит
    assert _lines(rows)[1:] == ['deploy-prod not_run -..- (-)', 'hold-prod blocked -..- (-)']
    assert [r['seconds'] for r in rows[1:]] == [None, None]
    assert calls == []  # у не начинавшихся джоб карточку не выпрашиваем


def test_timeline_stop_read_from_job_card(monkeypatch):
    """В списке джоб только старт — стоп и длительность дочитываются из карточки джобы."""
    calls = _api(monkeypatch,
                 {'wf': [_job('deploy-prod', start='2026-11-18T09:41:15Z', number=4)]},
                 cards={'deploy-prod': {'started_at': '2026-11-18T09:41:15Z',
                                        'finished_at': '2026-11-18T09:45:02Z'}})

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    assert calls == ['deploy-prod']
    assert _lines(rows) == [
        'deploy-prod success 2026-11-18T09:41:15Z..2026-11-18T09:45:02Z (3m47s)']
    assert rows[0]['job_number'] == 4 and rows[0]['workflow'] == 'wf'


def test_timeline_unreachable_job_card_leaves_row_without_times(monkeypatch):
    """Карточка джобы недоступна — трасса всё равно сходится, джоба остаётся без времён."""
    _api(monkeypatch, {'wf': [_job('deploy-prod', start='2026-11-18T09:41:15Z')]})

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    assert _lines(rows) == ['deploy-prod success 2026-11-18T09:41:15Z..- (-)']


def test_timeline_duration_from_api_field_when_stop_absent(monkeypatch):
    """Длительность из ответа API (`duration`) не выдумывает стоп: его может и не быть."""
    _api(monkeypatch, {'wf': [_job('build', status='running',
                                  start='2026-11-18T09:31:00Z', duration=95)]})

    rows = release.circleci_release_timeline(_SLUG, _PIPE)

    assert _lines(rows) == ['build running 2026-11-18T09:31:00Z..- (1m35s)']


def test_timeline_unknown_pipeline_raises(monkeypatch):
    """Номера пайплайна нет — RuntimeError с внятным текстом, а не пустой список."""
    monkeypatch.setattr(release, 'circleci_api_pipeline', lambda *a, **k: {})

    with pytest.raises(RuntimeError, match='не видно'):
        release.circleci_release_timeline(_SLUG, 999)


# ── времена выкладки ──

def test_deploy_times_take_latest_successful_deploy(monkeypatch):
    """`deployed_at` — стоп последней успешной `deploy*`; провалившуюся не считаем."""
    rows = [
        {'name': 'deploy-dev', 'status': 'success', 'stopped_at': '2026-11-18T09:20:00Z'},
        {'name': 'deploy-stage', 'status': 'failed', 'stopped_at': '2026-11-18T09:25:00Z'},
        {'name': 'deploy-prod', 'status': 'success', 'stopped_at': '2026-11-18T09:45:02Z'},
        {'name': 'hold-prod', 'status': 'success', 'stopped_at': '2026-11-18T09:41:12Z'},
    ]

    assert release.circleci_release_deploy_times(rows) == {
        'deployed_at': '2026-11-18T09:45:02Z', 'hold_approved_at': '2026-11-18T09:41:12Z'}


def test_deploy_times_empty_while_hold_waits(monkeypatch):
    """Пайплайн встал на одобрение: ни выкладки, ни кнопки — ключей нет вовсе."""
    rows = [{'name': 'hold-prod', 'status': 'blocked', 'stopped_at': ''}]

    assert release.circleci_release_deploy_times(rows) == {}


# ── ожидание: итог плюс трасса ──

def _last(**statuses) -> dict:
    """Снимок пайплайна таким, каким его отдаёт `circleci_api_latest_jobs`."""
    return {'number': _PIPE, 'state': 'executed', 'revision': 'a' * 40,
            'workflows': {n: {'status': s, 'jobs': {}} for n, s in statuses.items()}}


def test_wait_until_done_adds_timeline_and_deployed_at(monkeypatch):
    """Дошёл до success — в результате есть трасса и `deployed_at` со `hold_approved_at`."""
    monkeypatch.setattr(release, 'circleci_api_latest_jobs',
                        lambda slug, branch: _last(**{'build-n-deploy': 'success'}))
    _api(monkeypatch, {'wf': [
        _job('hold-prod', start='2026-11-18T09:32:14Z', stop='2026-11-18T09:41:12Z'),
        _job('deploy-prod', start='2026-11-18T09:41:15Z', stop='2026-11-18T09:45:02Z', number=4),
    ]})

    got = release.circleci_release_wait(_SLUG, 'v3.1.72')

    assert got['state'] == 'success' and got['number'] == _PIPE
    assert [r['name'] for r in got['timeline']] == ['hold-prod', 'deploy-prod']
    assert got['deployed_at'] == '2026-11-18T09:45:02Z'
    assert got['hold_approved_at'] == '2026-11-18T09:41:12Z'


def test_wait_on_hold_has_no_deployed_at(monkeypatch):
    """Встали на approvals: `deployed_at` в результате нет, трасса есть."""
    monkeypatch.setattr(release, 'circleci_api_latest_jobs',
                        lambda slug, branch: _last(**{'build-n-deploy': 'on_hold'}))
    _api(monkeypatch, {'wf': [_job('build', start='2026-11-18T09:31:00Z',
                                   stop='2026-11-18T09:36:00Z'),
                              _job('hold-prod', status='blocked')]})

    got = release.circleci_release_wait(_SLUG, 'v3.1.72')

    assert got['state'] == 'hold'
    assert 'deployed_at' not in got and 'hold_approved_at' not in got
    assert _lines(got['timeline'])[-1] == 'hold-prod blocked -..- (-)'


def test_wait_keeps_state_when_timeline_api_fails(monkeypatch):
    """Трасса недоступна — ожидание не падает и исход не меняет, причина названа."""
    monkeypatch.setattr(release, 'circleci_api_latest_jobs',
                        lambda slug, branch: _last(**{'build-n-deploy': 'failed'}))
    monkeypatch.setattr(release, 'circleci_api_pipeline',
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError('404 pipeline')))

    got = release.circleci_release_wait(_SLUG, 'v3.1.72')

    assert got['state'] == 'failed' and 'timeline' not in got
    assert '404' in got['timeline_error']


# ── CLI: формат итога ──

def _cli_ready(monkeypatch):
    monkeypatch.setattr(release, 'circleci_api_slug', lambda repo='.': _SLUG)


def test_cli_wait_appends_keys_after_pipeline(monkeypatch, capsys):
    """Строка итога совместима: `RESULT=… tag=… pipeline=…` без изменений, ключи — в конце."""
    _cli_ready(monkeypatch)
    monkeypatch.setattr(release, 'circleci_api_latest_jobs',
                        lambda slug, branch: _last(**{'build-n-deploy': 'success'}))
    _api(monkeypatch, {'wf': [
        _job('hold-prod', start='2026-11-18T09:32:14Z', stop='2026-11-18T09:41:12Z'),
        _job('deploy-prod', start='2026-11-18T09:41:15Z', stop='2026-11-18T09:45:02Z'),
    ]})

    with pytest.raises(SystemExit) as stop:
        release._cli(['wait', '--repo', '/repo', '--tag', 'v3.1.72'])

    out = capsys.readouterr().out.splitlines()
    assert stop.value.code == 0
    assert out[-1].startswith(f'RESULT=SUCCESS tag=v3.1.72 pipeline={_PIPE} ')
    assert out[-1].endswith('deployed_at=2026-11-18T09:45:02Z '
                            'hold_approved_at=2026-11-18T09:41:12Z')
    assert '    deploy-prod success 2026-11-18T09:41:15Z..2026-11-18T09:45:02Z (3m47s)' in out


def test_cli_hold_result_keeps_code_five_and_no_deploy_keys(monkeypatch, capsys):
    """Hold: код 5 и в итоге нет ни `deployed_at`, ни `hold_approved_at`."""
    _cli_ready(monkeypatch)
    monkeypatch.setattr(release, 'circleci_api_latest_jobs',
                        lambda slug, branch: _last(**{'build-n-deploy': 'on_hold'}))
    _api(monkeypatch, {'wf': [_job('hold-prod', status='blocked')]})

    with pytest.raises(SystemExit) as stop:
        release._cli(['wait', '--repo', '/repo', '--tag', 'v3.1.72'])

    out = capsys.readouterr().out
    assert stop.value.code == 5
    assert f'RESULT=HOLD_WAITING_APPROVAL tag=v3.1.72 pipeline={_PIPE}\n' in out


def test_cli_timeline_by_tag_prints_rows_and_times(monkeypatch, capsys):
    """`timeline --tag` сам находит пайплайн тега и печатает трассу с временами выкладки."""
    _cli_ready(monkeypatch)
    calls = _api(monkeypatch, {'wf': [
        _job('deploy-prod', start='2026-11-18T09:41:15Z', stop='2026-11-18T09:45:02Z'),
        _job('hold-prod', start='2026-11-18T09:32:14Z', stop='2026-11-18T09:41:12Z'),
    ]})

    release._cli(['timeline', '--repo', '/repo', '--tag', 'v3.1.72'])

    out = capsys.readouterr().out.splitlines()
    assert out[0] == f'пайплайн #{_PIPE} {_SLUG}'
    assert out[1] == '  hold-prod success 2026-11-18T09:32:14Z..2026-11-18T09:41:12Z (8m58s)'
    assert out[-1] == '  deployed_at=2026-11-18T09:45:02Z hold_approved_at=2026-11-18T09:41:12Z'
    assert calls == []


def test_cli_timeline_needs_tag_or_pipeline(monkeypatch):
    _cli_ready(monkeypatch)
    with pytest.raises(SystemExit):
        release._cli(['timeline', '--repo', '/repo'])


def test_cli_timeline_without_visible_pipeline_stops(monkeypatch):
    _cli_ready(monkeypatch)
    monkeypatch.setattr(release, 'circleci_api_pipeline', lambda slug, branch='': {})

    with pytest.raises(SystemExit, match='не видно'):
        release._cli(['timeline', '--repo', '/repo', '--tag', 'v3.1.72'])
