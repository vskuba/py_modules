"""Тесты jira_api: перевод задачи в статус и «pushed to Prod»; HTTP подменён
(`jira_api_request`), сеть не нужна."""
import sys

import pytest

from jira_ import jira_api

ENV = {'url': 'https://site.test', 'email': 'me@test', 'token': 't', 'aliases': {'TIER': 'TIER3'}}

TRANSITIONS = {'transitions': [
    {'id': '11', 'name': 'Start Work', 'to': {'name': 'In Progress'}},
    {'id': '31', 'name': 'Done', 'to': {'name': 'Done'}},
]}


def _recorder(got):
    """Подмена `jira_api_request`: пишет вызовы, на GET transitions отдаёт `got`."""
    calls = []
    def request(method, path, body=None, env=None, **kw):
        calls.append((method, path, body))
        return got if method == 'GET' else None
    return request, calls


def test_issue_move_posts_transition_id_of_target_name(monkeypatch):
    """Имя цели → id перехода: POST на тот же transitions-эндпоинт с `{'transition': {'id': …}}`."""
    request, calls = _recorder(TRANSITIONS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('TIER-1635', 'Done', env=ENV) is True

    # ключ прогнан через алиасы: TIER -> TIER3
    assert calls[0] == ('GET', 'rest/api/3/issue/TIER3-1635/transitions', None)
    assert calls[1] == ('POST', 'rest/api/3/issue/TIER3-1635/transitions',
                        {'transition': {'id': '31'}})


def test_issue_move_matches_name_case_insensitively(monkeypatch):
    request, calls = _recorder(TRANSITIONS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('T1-1', 'in progress', env=ENV) is True
    assert calls[-1][2] == {'transition': {'id': '11'}}


def test_issue_move_false_when_status_not_adjacent(monkeypatch):
    """Статуса нет среди доступных переходов — False, POST не было."""
    request, calls = _recorder(TRANSITIONS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('T1-1', 'In Backlog', env=ENV) is False
    assert [c for c in calls if c[0] == 'POST'] == []


def test_issue_transitions_returns_target_names(monkeypatch):
    request, _ = _recorder(TRANSITIONS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_transitions('T1-1', env=ENV) == ['In Progress', 'Done']


def test_issue_transitions_empty_on_empty_answer(monkeypatch):
    request, _ = _recorder(None)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_transitions('T1-1', env=ENV) == []
    assert jira_api.jira_api_issue_move('T1-1', 'Done', env=ENV) is False


# ── pushed to Prod ─────────────────────────────────────────────────────────────

ME = {'accountId': 'me-1', 'displayName': 'Владелец токена'}
QA_REC = {'items': [{'field': 'status', 'fromString': 'In Progress', 'toString': 'QA Verified',
                     'author': {'accountId': 'qa-1', 'displayName': 'QA Person'}}]}


def _prod_api(pages, reporter=None, me=ME, user=None):
    """Подмена `jira_api_request`: история — `pages` {startAt: страница}, задача — `reporter`,
    `myself` — `me`, `user` — `user`; любой POST (комментарий) — id 777."""
    calls = []

    def request(method, path, body=None, params=None, env=None, **kw):
        calls.append((method, path, body))
        if path.endswith('/changelog'):
            return pages.get((params or {}).get('startAt', 0), {'values': [], 'isLast': True})
        if path == 'rest/api/3/myself':
            return me
        if path == 'rest/api/3/user':
            return user
        if method == 'POST':
            return {'id': '777'}
        return {'fields': {'reporter': reporter}}

    return request, calls


def _posted(calls):
    """Тело ADF последнего POST (комментария) — первым абзацем."""
    return calls[-1][2]['body']['content'][0]


def test_prod_pushed_mentions_author_of_qa_verified(monkeypatch):
    """Командный обряд: тело = mention автора последнего перевода в «QA Verified» + « I pushed to Prod»."""
    request, calls = _prod_api({0: {'values': [QA_REC], 'isLast': True}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('CAS-2159', env=ENV)

    assert got['qa'] == {'accountId': 'qa-1', 'displayName': 'QA Person'}
    assert got['comment'] == {'id': '777'}
    assert ('GET', 'rest/api/3/issue/CAS-2159/changelog') in [c[:2] for c in calls]
    assert calls[-1][:2] == ('POST', 'rest/api/3/issue/CAS-2159/comment')
    assert _posted(calls) == {'type': 'paragraph', 'content': [
        {'type': 'mention', 'attrs': {'id': 'qa-1', 'text': '@QA Person'}},
        {'type': 'text', 'text': ' I pushed to Prod'}]}


def test_prod_pushed_skips_changelog_entries_without_author(monkeypatch):
    """Без `author` запись пропускается ищется дальше (на этом ad-hoc скрипт падал KeyError'ом);
    смена не статуса — тоже мимо."""
    pages = {0: {'values': [
        QA_REC,
        {'items': [{'field': 'status', 'toString': 'QA Verified'}]},  # без author — пропускаем
        {'items': [{'field': 'fixVersions', 'toString': 'QA Verified',
                    'author': {'accountId': 'no', 'displayName': 'no'}}]},  # не смена статуса
    ], 'isLast': True}}
    request, calls = _prod_api(pages)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('CAS-2159', env=ENV)

    assert got['qa'] == {'accountId': 'qa-1', 'displayName': 'QA Person'}


def test_prod_pushed_takes_last_author_across_pages(monkeypatch):
    """История листается `startAt`: берётся автор последнего перевода, даже в следующей странице."""
    first = [{'items': [{'field': 'status', 'toString': 'In Progress'}]} for _ in range(100)]
    late = {'items': [{'field': 'status', 'toString': 'QA Verified',
                       'author': {'accountId': 'qa-2', 'displayName': 'Поздний QA'}}]}
    request, calls = _prod_api({0: {'values': first, 'isLast': False},
                                100: {'values': [late], 'isLast': True}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('CAS-2159', env=ENV)

    assert got['qa'] == {'accountId': 'qa-2', 'displayName': 'Поздний QA'}
    assert sum(1 for m, p, _ in calls if p.endswith('/changelog')) == 2


def test_prod_pushed_falls_back_to_reporter(monkeypatch):
    """«QA Verified» в истории нет — упоминается репортёр; ключ прогнан через алиасы."""
    request, calls = _prod_api({}, reporter={'accountId': 'rep-1', 'displayName': 'Репортёр'})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('TIER-1635', env=ENV)

    assert got['qa'] == {'accountId': 'rep-1', 'displayName': 'Репортёр'}
    assert calls[-1][:2] == ('POST', 'rest/api/3/issue/TIER3-1635/comment')
    assert ('GET', 'rest/api/3/myself', None) in calls


def test_issue_qa_none_when_reporter_is_token_owner(monkeypatch):
    """Репортёр = владелец токена — QA нет; без mention публикация запрещена явной просьбой --mention."""
    request, calls = _prod_api({}, reporter=ME)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_qa('CAS-2193', env=ENV) is None

    with pytest.raises(RuntimeError) as err:
        jira_api.jira_api_prod_pushed('CAS-2193', env=ENV)
    assert '--mention' in str(err.value)
    assert [c for c in calls if c[0] == 'POST'] == []


def test_prod_pushed_dry_posts_nothing(monkeypatch):
    """dry: QA найден, текст собран — ни одного POST."""
    request, calls = _prod_api({0: {'values': [QA_REC], 'isLast': True}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('CAS-2159', env=ENV, dry=True)

    assert got['comment'] is None
    assert got['text'] == '[~accountid:qa-1|QA Person] I pushed to Prod'
    assert [c for c in calls if c[0] == 'POST'] == []


def test_prod_pushed_mention_by_account_id_looks_up_name(monkeypatch):
    """mention строкой — имя доуточняется `rest/api/3/user`, историю не листает."""
    request, calls = _prod_api({}, user={'accountId': 'u-9', 'displayName': 'Ваня'})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    got = jira_api.jira_api_prod_pushed('CAS-2159', mention='u-9', env=ENV)

    assert got['qa'] == {'accountId': 'u-9', 'displayName': 'Ваня'}
    assert [c for c in calls if c[1].endswith('/changelog')] == []
    assert _posted(calls)['content'][0]['attrs']['id'] == 'u-9'


def test_cli_prod_pushed_dry_posts_nothing(monkeypatch, capsys):
    """CLI --dry по нескольким ключам релиза: печатает кого упомянет и текст, не публикует."""
    request, calls = _prod_api({0: {'values': [QA_REC], 'isLast': True}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'prod-pushed', 'CAS-2193', 'CAS-2197', '--dry'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert 'CAS-2193' in out and 'CAS-2197' in out and '@QA Person I pushed to Prod' in out
    assert [c for c in calls if c[0] == 'POST'] == []


def test_cli_prod_pushed_without_qa_exits_asking_mention(monkeypatch, capsys):
    """QA не нашёлся нигде — ненулевой выход с просьбой --mention, не опубликовано ничего."""
    request, calls = _prod_api({}, reporter=ME)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'prod-pushed', 'CAS-2193'])

    code = 0
    try:
        jira_api._jira_main()
    except SystemExit as exit:
        code = exit.code
    err = capsys.readouterr().err

    assert code not in (None, 0)
    assert 'CAS-2193' in str(code) and '--mention' in str(code)
    assert [c for c in calls if c[0] == 'POST'] == []


def test_cli_prod_pushed_mention_fallback_once_per_run(monkeypatch, capsys):
    """--mention закрывает ключи без QA; человека по accountId зовёт один раз на прогон."""
    request, calls = _prod_api({}, reporter=ME, user={'accountId': 'u-9', 'displayName': 'Ваня'})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'prod-pushed', 'CAS-2193', 'CAS-2197',
                                      '--mention', 'u-9'])

    jira_api._jira_main()

    assert sum(1 for m, p, _ in calls if p == 'rest/api/3/user') == 1
    posts = [c for c in calls if c[0] == 'POST']
    assert [p for _, p, _ in posts] == ['rest/api/3/issue/CAS-2193/comment',
                                        'rest/api/3/issue/CAS-2197/comment']


def test_issue_qa_skips_token_owner_in_changelog(monkeypatch):
    """Хозяин сам перевёл задачу в «QA Verified» (CAS-2210, 2026-12-02): себя не упоминаем,
    берём более ранний перевод другого человека."""
    mine = {'items': [{'field': 'status', 'toString': 'QA Verified',
                       'author': {'accountId': ME['accountId'], 'displayName': 'me'}}]}
    request, _ = _prod_api({0: {'values': [QA_REC, mine], 'isLast': True}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_qa('CAS-2210', env=ENV) == {'accountId': 'qa-1',
                                                                 'displayName': 'QA Person'}


# ── ветки задачи: панель «Development» ──────────────────────────────────────────────

APP_TYPE = 'oAuth-com.github.integration.production'  # так «GitHub» выглядит в summary изнутри
SUMMARY = {'summary': {  # форма живого ответа Jira Cloud (2026-12-02)
    'issueId': '10101',
    'pullrequest': {'byInstanceType': {APP_TYPE: {'name': 'GitHub', 'type': 'pullrequest'}}},
    'branch': {'byInstanceType': {APP_TYPE: {'name': 'GitHub', 'type': 'branch'}}}}}


def _pr(repo, source, target, status, url=''):
    return {'repositoryName': repo, 'url': url, 'source': {'branch': source},
            'destination': {'branch': target}, 'status': status}


def _dev_api(prs=(), branches=(), summary=SUMMARY):
    """Подмена `jira_api_request`: id задачи, summary — `summary`, detail по dataType:
    PR'ы — как даны, ветки — пары `(repo, name)` (со своим `repository.name`, как в API)."""
    calls = []

    def request(method, path, body=None, params=None, env=None, **kw):
        params = dict(params or {})
        calls.append((method, path, params))
        if path.startswith('rest/api/3/issue/'):
            return {'id': '10101'}
        if path.endswith('/issue/summary'):
            return summary
        if params.get('dataType') == 'pullrequest':
            return {'detail': [{'pullRequests': list(prs)}] if prs else []}
        return {'detail': [{'branches': [{'name': n, 'repository': {'name': repo}}
                                        for repo, n in branches]}]}

    return request, calls


def _cas_2097_api():
    """CAS-2097: в каждом cashier-репо ветки `CAS-2097` и `tempStagingS-2097` (эта — в staging)."""
    repos = ['BlackrockM/cashier-checkout', 'BlackrockM/cashier-payment']
    prs = [p for repo in repos for p in (
        _pr(repo, 'CAS-2097', 'dev', 'MERGED'), _pr(repo, 'CAS-2097', 'master', 'MERGED'),
        _pr(repo, 'tempStagingS-2097', 'staging', 'MERGED'))]
    branches = [b for repo in repos for b in ((repo, 'CAS-2097'), (repo, 'tempStagingS-2097'))]
    return _dev_api(prs=prs, branches=branches)


# TIER3-1632, сверено живьём 2026-12-02.
TIER_1632_PRS = [
    _pr('BlackrockM/payment-gateway', 'feature/TIER-1632-rapyd-wallets', 'dev', 'MERGED'),
    _pr('BlackrockM/payment-gateway', 'feature/TIER-1632-rapyd-wallets', 'staging', 'MERGED'),
    _pr('BlackrockM/payment-gateway', 'feature/TIER-1632-rapyd-wallets', 'master', 'MERGED'),
    # cashier-service-apm: в dev/staging ушло служебными ветками (прямые PR — DECLINED),
    # в master — прямо из ветки задачи
    _pr('BlackrockM/cashier-service-apm', 'feature/TIER-1632-rapyd-wallets', 'master', 'MERGED'),
    _pr('BlackrockM/cashier-service-apm', 'feature/TIER-1632-rapyd-wallets-dev', 'dev', 'DECLINED'),
    _pr('BlackrockM/cashier-service-apm', 'feature/TIER-1632-rapyd-wallets-staging', 'staging',
        'DECLINED'),
    _pr('BlackrockM/ng-service-wallet', 'TL-22538', 'dev', 'MERGED'),
    _pr('BlackrockM/ng-service-wallet', 'TL-22538', 'master', 'MERGED'),  # репо другой команды
]


def test_issue_branches_folds_service_branches_into_task_branch(monkeypatch):
    """TIER3-1632: строка на пару (репо, ветка); `feature/X-dev`/`-staging` — та же feature/X;
    репо другой команды виден; ключ прогнан через алиасы."""
    request, calls = _dev_api(prs=TIER_1632_PRS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    rows = jira_api.jira_api_issue_branches('TIER-1632', env=ENV)

    assert calls[0] == ('GET', 'rest/api/3/issue/TIER3-1632', {'fields': 'summary'})
    assert [(r['repo'], r['branch'], r['targets']) for r in rows] == [
        ('BlackrockM/cashier-service-apm', 'feature/TIER-1632-rapyd-wallets',
         {'dev': 'DECLINED', 'staging': 'DECLINED', 'master': 'MERGED'}),
        ('BlackrockM/ng-service-wallet', 'TL-22538', {'dev': 'MERGED', 'master': 'MERGED'}),
        ('BlackrockM/payment-gateway', 'feature/TIER-1632-rapyd-wallets',
         {'dev': 'MERGED', 'staging': 'MERGED', 'master': 'MERGED'})]


def test_issue_branches_asks_detail_with_application_type_from_summary(monkeypatch):
    """applicationType берут из summary, не по имени: «GitHub» здесь —
    `oAuth-com.github.integration.production`; detail спрашивают и для PR'ов, и для веток."""
    request, calls = _dev_api(prs=TIER_1632_PRS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    jira_api.jira_api_issue_branches('TIER3-1632', env=ENV)

    details = [params for _, path, params in calls if path.endswith('/issue/detail')]
    assert {d['applicationType'] for d in details} == {APP_TYPE}
    assert sorted(d['dataType'] for d in details) == ['branch', 'pullrequest']
    assert all(d['issueId'] == '10101' for d in details)


def test_issue_branches_empty_when_summary_has_no_integrations(monkeypatch):
    request, calls = _dev_api(summary={'response': {'pullrequest': {'byInstanceType': {}}}})
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_branches('AB-1', env=ENV) == []
    assert [1 for _, path, _ in calls if path.endswith('/issue/detail')] == []


def test_issue_branches_queries_branch_data_with_pullrequest_type_when_no_branch_section(
        monkeypatch):
    """Секции `branch` в summary нет — ветки всё равно спрашивают тем же типом, иначе
    ветки панели до нас не дошли бы."""
    summary = {'response': {'pullrequest': {'byInstanceType': {APP_TYPE: {'name': 'GitHub'}}}}}
    request, calls = _dev_api(summary=summary, branches=[('BlackrockM/cashier-x', 'feature/y')])
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    rows = jira_api.jira_api_issue_branches('AB-1', env=ENV)

    branch_calls = [params for _, path, params in calls
                    if path.endswith('/issue/detail') and params.get('dataType') == 'branch']
    assert [b['applicationType'] for b in branch_calls] == [APP_TYPE]
    assert [(r['repo'], r['branch'], r['targets']) for r in rows] == \
           [('BlackrockM/cashier-x', 'feature/y', {})]


def test_issue_branches_raises_when_issue_id_missing(monkeypatch):
    def request(method, path, body=None, params=None, env=None, **kw):
        return None if path.startswith('rest/api/3/issue/') else SUMMARY
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    with pytest.raises(RuntimeError):
        jira_api.jira_api_issue_branches('AB-1', env=ENV)


def test_issue_branches_keeps_best_status_and_lists_live_prs(monkeypatch):
    """В цель — лучший статус (MERGED > OPEN > DECLINED); живые PR'ы — все как есть
    в `open_prs`, даже когда цель уже закрыта другим PR."""
    prs = [_pr('R/a', 'b', 'dev', 'DECLINED'),
           _pr('R/a', 'b', 'dev', 'OPEN', 'https://git/pr/1'),
           _pr('R/a', 'b', 'staging', 'MERGED'),
           _pr('R/a', 'b', 'master', 'MERGED'),
           _pr('R/a', 'b', 'master', 'OPEN', 'https://git/pr/2')]
    request, _ = _dev_api(prs=prs)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    rows = jira_api.jira_api_issue_branches('AB-1', env=ENV)

    assert rows[0]['targets'] == {'dev': 'OPEN', 'staging': 'MERGED', 'master': 'MERGED'}
    assert [(p['url'], p['target']) for p in rows[0]['open_prs']] == \
           [('https://git/pr/1', 'dev'), ('https://git/pr/2', 'master')]


def test_issue_branches_adds_branch_rows_without_prs(monkeypatch):
    """Данные `branch` добавляют строки без PR'ов — с пустыми `targets`, ветка видна."""
    request, _ = _dev_api(prs=TIER_1632_PRS[:3],
                          branches=[('BlackrockM/cashier-service-apm', 'CAS-2097')])
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    rows = jira_api.jira_api_issue_branches('TIER3-1632', env=ENV)

    assert [(r['repo'], r['branch'], r['targets']) for r in rows] == [
        ('BlackrockM/cashier-service-apm', 'CAS-2097', {}),
        ('BlackrockM/payment-gateway', 'feature/TIER-1632-rapyd-wallets',
         {'dev': 'MERGED', 'staging': 'MERGED', 'master': 'MERGED'})]


def test_issue_branches_cas2097_task_and_temp_staging_branches(monkeypatch):
    """CAS-2097: в каждом репо две ветки — задача и авто-tempStaging (→ staging);
    не выпущенным считается только tempStaging."""
    request, _ = _cas_2097_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    rows = jira_api.jira_api_issue_branches('CAS-2097', env=ENV)

    assert [(r['repo'], r['branch'], r['targets']) for r in rows] == [
        ('BlackrockM/cashier-checkout', 'CAS-2097', {'dev': 'MERGED', 'master': 'MERGED'}),
        ('BlackrockM/cashier-checkout', 'tempStagingS-2097', {'staging': 'MERGED'}),
        ('BlackrockM/cashier-payment', 'CAS-2097', {'dev': 'MERGED', 'master': 'MERGED'}),
        ('BlackrockM/cashier-payment', 'tempStagingS-2097', {'staging': 'MERGED'})]
    assert [(g['repo'], g['branch']) for g in jira_api.jira_api_release_gaps(rows)] == [
        ('BlackrockM/cashier-checkout', 'tempStagingS-2097'),
        ('BlackrockM/cashier-payment', 'tempStagingS-2097')]


def test_release_gaps_keeps_only_unreleased_rows():
    row = lambda branch, **targets: {'repo': 'R/a', 'branch': branch,
                                     'targets': targets, 'open_prs': []}
    rows = [row('released', dev='MERGED', staging='MERGED', master='MERGED'),
            row('in-dev-only', dev='MERGED'),
            row('in-staging-open-master', staging='MERGED', master='OPEN'),
            row('declined-everywhere', dev='DECLINED', master='MERGED'),
            row('branch-only'),
            {'repo': 'R/a', 'branch': 'prod-pending',
             'targets': {'staging': 'MERGED', 'prod': 'OPEN'}, 'open_prs': []}]

    assert [r['branch'] for r in jira_api.jira_api_release_gaps(rows)] == \
           ['in-dev-only', 'in-staging-open-master', 'prod-pending']
    assert [r['branch'] for r in jira_api.jira_api_release_gaps(rows, base='prod',
                                                                from_=('staging',))] == \
           ['released', 'in-staging-open-master', 'prod-pending']


def test_branches_table_marks_foreign_repos_keeping_them_visible(monkeypatch):
    request, _ = _dev_api(prs=TIER_1632_PRS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    rows = jira_api.jira_api_issue_branches('TIER3-1632', env=ENV)

    lines = jira_api.jira_api_branches_table(rows, owner='BlackrockM',
                                            prefix='cashier-').splitlines()

    assert lines[0].split() == ['repo', 'branch', 'dev', 'staging', 'master']
    assert lines[1].split() == ['cashier-service-apm', 'feature/TIER-1632-rapyd-wallets',
                                'DECLINED', 'DECLINED', 'MERGED']
    assert lines[2].split() == ['ng-service-wallet*', 'TL-22538', 'MERGED', '—', 'MERGED']
    assert lines[3].split() == ['payment-gateway*', 'feature/TIER-1632-rapyd-wallets',
                                'MERGED', 'MERGED', 'MERGED']
    assert lines[5].startswith('* —')


def test_branches_table_owner_match_marks_nothing(monkeypatch):
    request, _ = _dev_api(prs=TIER_1632_PRS)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    rows = jira_api.jira_api_issue_branches('TIER3-1632', env=ENV)

    table = jira_api.jira_api_branches_table(rows, owner='BlackrockM')

    assert '*' not in table
    assert 'cashier-service-apm ' in table


def test_branches_table_puts_extra_targets_after_the_bases():
    rows = [{'repo': 'BlackrockM/cashier-x', 'branch': 'feature/y',
             'targets': {'prod': 'OPEN', 'master': 'MERGED', 'dev': 'MERGED'}, 'open_prs': []}]

    lines = jira_api.jira_api_branches_table(rows).splitlines()

    assert lines[0].split() == ['repo', 'branch', 'dev', 'staging', 'master', 'prod']
    assert lines[1].split() == ['cashier-x', 'feature/y', 'MERGED', '—', 'MERGED', 'OPEN']


def test_branches_table_without_rows_says_nothing_found():
    assert jira_api.jira_api_branches_table([]) == 'нет связанных веток и PR'


def test_cli_branches_prints_table_by_repos(monkeypatch, capsys):
    request, _ = _cas_2097_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'branches', 'CAS-2097',
                                      '--owner', 'BlackrockM', '--prefix', 'cashier-'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert 'cashier-checkout' in out and 'tempStagingS-2097' in out and '*' not in out


def test_cli_branches_gaps_lists_only_unreleased(monkeypatch, capsys):
    request, _ = _cas_2097_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'branches', 'CAS-2097', '--gaps'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert out.count('tempStagingS-2097') == 2
    assert 'CAS-2097' not in out


def test_issue_describe_embeds_attachments_as_media(monkeypatch):
    """`!имя!` описания — узел mediaSingle с uuid вложения, а не текст."""
    calls = []
    monkeypatch.setattr(jira_api, 'jira_api_attachments_media', lambda key, env=None: {'shot.png': 'uuid-1'})
    monkeypatch.setattr(jira_api, 'jira_api_request', lambda method, path, body=None, env=None, **kw: calls.append((method, path, body)))
    jira_api.jira_api_issue_describe('CAS-1', 'Error below.\n\n!shot.png!', env=ENV)
    method, path, body = calls[0]
    assert (method, path) == ('PUT', 'rest/api/3/issue/CAS-1')
    assert '"uuid-1"' in str(body).replace("'", '"') and '!shot.png!' not in str(body)


def test_issue_describe_fails_on_missing_attachment(monkeypatch):
    monkeypatch.setattr(jira_api, 'jira_api_attachments_media', lambda key, env=None: {})
    monkeypatch.setattr(jira_api, 'jira_api_request', lambda *a, **kw: pytest.fail('не должно писать'))
    with pytest.raises(RuntimeError, match='shot.png'):
        jira_api.jira_api_issue_describe('CAS-1', '!shot.png!', env=ENV)


def test_issue_create_with_attach_describes_with_images(monkeypatch):
    order = []
    def request(method, path, body=None, env=None, **kw):
        order.append((method, path))
        return {'accountId': 'me'} if path.endswith('myself') else {'key': 'CAS-9', 'id': '9'}
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach', lambda key, paths, env=None: order.append(('attach', key)))
    monkeypatch.setattr(jira_api, 'jira_api_issue_describe', lambda key, text, env=None: order.append(('describe', key)))
    created = jira_api.jira_api_issue_create('CAS', 'S', 'text\n\n!a.png!', env=ENV, attach=['/tmp/a.png'])
    assert created['key'] == 'CAS-9'
    assert order[-2:] == [('attach', 'CAS-9'), ('describe', 'CAS-9')]


def test_adf_text_reads_media_back_as_markup():
    """Картинка с alt → `!имя!`: прочитанное описание пишется обратно без потери картинок."""
    doc = jira_api.jira_api_text_adf('Before.\n\n!shot.png!\n\nAfter.', {'shot.png': 'uuid-1'})
    text = jira_api.jira_api_adf_text(doc)
    assert '!shot.png!' in text and 'Before.' in text and 'After.' in text
    again = jira_api.jira_api_text_adf(text, {'shot.png': 'uuid-1'})
    assert [n['type'] for n in again['content']] == [n['type'] for n in doc['content']]


def test_attach_sends_one_request_per_file(monkeypatch, tmp_path):
    """Несколько файлов одним телом висли — каждый файл уходит своим запросом."""
    files = []
    for name in ('a.png', 'b.png', 'c.png'):
        (tmp_path / name).write_bytes(b'x')
        files.append(str(tmp_path / name))
    calls = []
    def request(method, path, body=None, env=None, raw=None, headers=None, **kw):
        calls.append(raw.count(b'filename='))
        return [{'id': str(len(calls))}]
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    got = jira_api.jira_api_attach('CAS-1', files, env=ENV)
    assert calls == [1, 1, 1] and [a['id'] for a in got] == ['1', '2', '3']


# ── текст задачи по CLI ───────────────────────────────────────────────────────

ISSUE_TEXT = {'key': 'TIER3-1635', 'fields': {
    'summary': 'Отваливается платёж', 'issuetype': {'name': 'Story'},
    'status': {'name': 'In Progress'}, 'assignee': {'displayName': 'Ваня'},
    'reporter': {'displayName': 'Оля'}, 'priority': {'name': 'High'},
    'created': '2026-11-28T09:00:00.000+0000', 'updated': '2026-11-30T10:00:00.000+0000',
    'description': {'content': [
        {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'Шлюз отвечает 502.'}]}]},
    'comment': {'comments': [
        {'author': {'displayName': 'QA Person'}, 'created': '2026-11-30T10:00:00.000+0000',
         'body': {'content': [
             {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'Проверил, работает.'}]}]}}]},
}}


def test_cli_issue_text_prints_task_as_text(monkeypatch, capsys):
    """CLI `issue-text KEY` — читаемый текст: шапка, описание, комментарии; ключ — через алиасы."""
    monkeypatch.setattr(jira_api, 'jira_api_request', lambda *a, **kw: ISSUE_TEXT)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'issue-text', 'TIER-1635'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert 'TIER3-1635' in out and '[Story]' in out and 'Отваливается платёж' in out
    assert '## Описание' in out and 'Шлюз отвечает 502.' in out
    assert '## Комментарии (1)' in out and 'Проверил, работает.' in out


def test_cli_underscore_variant_runs_as_dehyphenated(monkeypatch, capsys):
    """`issue_text` вместо `issue-text` — не отказ: вариант с `_` принимается сам."""
    monkeypatch.setattr(jira_api, 'jira_api_request', lambda *a, **kw: ISSUE_TEXT)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'issue_text', 'TIER-1635'])

    jira_api._jira_main()

    err = capsys.readouterr().err
    assert 'issue_text → issue-text' in err


def test_cli_wrong_subcommand_says_did_you_mean(monkeypatch, capsys):
    """Опечатка в подкоманде: отказ кода 2 и подсказка `did you mean: issue-text`."""
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'issue_textx', 'TIER-1635'])

    with pytest.raises(SystemExit) as gone:
        jira_api._jira_main()

    assert gone.value.code == 2
    err = capsys.readouterr().err
    assert 'invalid choice' in err and 'did you mean: issue-text' in err
# ── move через промежуточные статусы (CAS-1761) ────────────────────────────────

STATUSES = ('Backlog', 'Ready for Dev', 'In Progress', 'Code Review',
            'Developer Verification', 'Ready for QA')
QA_SCREEN = {'customfield_10207': {'required': True, 'name': 'Deployment plan'},
             'customfield_10385': {'required': True, 'name': 'Migrations'},
             'timespent': {'required': True, 'name': 'Time Spent'}}
# схемы — как их отдаёт живой `rest/api/3/field` (сверено 2026-12-05 на CAS-2175)
TEXTAREA = 'com.atlassian.jira.plugin.system.customfieldtypes:textarea'
FIELDS_META = [
    {'id': 'customfield_10207', 'name': 'Deployment plan',
     'schema': {'type': 'string', 'custom': TEXTAREA, 'customId': 10207}},
    {'id': 'customfield_10385', 'name': 'Migrations',
     'schema': {'type': 'string', 'custom': TEXTAREA, 'customId': 10385}},
    {'id': 'resolution', 'name': 'Resolution', 'schema': {'type': 'resolution', 'system': 'resolution'}},
    {'id': 'summary', 'name': 'Summary', 'schema': {'type': 'string', 'system': 'summary'}},
]


def test_resolve_fields_shapes_value_by_live_schema(monkeypatch):
    monkeypatch.setattr(jira_api, 'jira_api_request', lambda *a, **kw: FIELDS_META)
    meta = jira_api._jira_field_meta({})

    out = jira_api._jira_resolve_fields(
        {'Deployment plan': 'No', 'Migrations': 'No', 'Resolution': 'Done', 'Summary': 'x'}, meta)

    assert out['customfield_10207']['type'] == 'doc'
    assert out['customfield_10385']['type'] == 'doc'
    assert out['resolution'] == {'name': 'Done'}
    assert out['summary'] == 'x'
PROJECT_STATUSES = {'CAS': {'10001': {'name': 'Workflow CAS (Task)',
                                      'statuses': [{'name': s} for s in STATUSES]}}}


def _t(tid, name, to, category='indeterminate', screen=None):
    t = {'id': tid, 'name': name, 'to': {'name': to, 'statusCategory': {'key': category}}}
    if screen:
        t['fields'] = screen
    return t


# workflow'а Task из In Progress в Ready for QA нет прямого — только через Code
# Review и Developer Verification; back-переходы существуют, но к цели не ведут
CHAIN = {
    'In Progress': [_t('2', 'To Backlog', 'Backlog', 'new'),
                    _t('11', 'Ready for Dev', 'Ready for Dev', 'new'),
                    _t('31', 'Pause', 'Dev Paused'),
                    _t('51', 'Submit for Review', 'Code Review')],
    'Code Review': [_t('2', 'To Backlog', 'Backlog', 'new'),
                    _t('11', 'Ready for Dev', 'Ready for Dev', 'new'),
                    _t('62', 'Request Changes', 'In Progress'),
                    _t('61', 'Approve Code', 'Developer Verification')],
    'Developer Verification': [_t('71', 'Send to QA', 'Ready for QA', screen=QA_SCREEN),
                               _t('72', 'Reject', 'Code Review')],
    'Ready for QA': [_t('81', 'QA Fail', 'In Progress')],
}


def _chain_api(start: str, chain: dict, workflow=None):
    """Подмена `jira_api_request` для move: переходы зависят от текущего статуса,
    POST передвигает модель задачи; workflow=None — `workflow/search` 403 (нет scope)."""
    tid_to_to = {t['id']: t['to']['name'] for ts in chain.values() for t in ts}
    state, calls = {'cur': start}, []

    def request(method, path, body=None, params=None, env=None, **kw):
        calls.append((method, path, body))
        if path.endswith('/transitions'):
            if method == 'POST':
                state['cur'] = tid_to_to[body['transition']['id']]
                return None
            return {'transitions': [dict(t) for t in chain[state['cur']]]}
        if path.startswith('rest/api/3/issue/'):
            return {'fields': {'status': {'name': state['cur'],
                                          'statusCategory': {'key': 'indeterminate'}},
                               'project': {'key': 'CAS'}, 'issuetype': {'id': '10001'}}}
        if path == 'rest/api/3/field':
            return FIELDS_META
        if path == 'rest/api/3/statuses':
            return PROJECT_STATUSES
        if path == 'rest/api/3/workflow/search':
            if workflow is None:
                raise RuntimeError('403 GET rest/api/3/workflow/search: no scope')
            return workflow
        raise AssertionError(f'неожидаемый запрос {method} {path}')

    return request, calls, state


def _workflow(from_to: list) -> dict:
    return {'workflows': [{
        'name': 'Workflow CAS (Task)', 'projectStatuses': [{'projectKey': 'CAS'}],
        'statuses': [{'id': str(i + 1), 'name': n} for i, n in enumerate(STATUSES)],
        'transitions': [{'type': 'transition', 'name': 't', 'from': [f], 'to': [t]}
                        for f, t in from_to]}]}


def test_issue_move_walks_forward_when_workflow_hidden(monkeypatch):
    """workflow не читается — жадный ход вперёд: In Progress → Code Review →
    Developer Verification → Ready for QA; ADF-поля завёрнуты, worklog один раз на финале."""
    request, calls, state = _chain_api('In Progress', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    ok = jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV,
                                      fields={'Deployment plan': 'No', 'Migrations': 'No'},
                                      update={'worklog': [{'add': {'timeSpent': '4h'}}]})

    assert ok is True and state['cur'] == 'Ready for QA'
    posts = [c[2] for c in calls if c[0] == 'POST']
    assert [p['transition']['id'] for p in posts] == ['51', '61', '71']
    assert all('fields' not in p and 'update' not in p for p in posts[:-1])  # промежуточные — налегке
    assert posts[-1]['fields']['customfield_10207'] == jira_api.jira_api_text_adf('No')
    assert posts[-1]['fields']['customfield_10385'] == jira_api.jira_api_text_adf('No')
    assert posts[-1]['update'] == {'worklog': [{'add': {'timeSpent': '4h'}}]}


def test_issue_move_missing_required_fields_names_them(monkeypatch):
    """Полей финального перехода нет — RuntimeError со списком «Имя» (id) и где встали;
    промежуточные шаги сделаны, POST неудачного перехода не было."""
    request, calls, state = _chain_api('In Progress', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    with pytest.raises(RuntimeError) as err:
        jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV)

    msg = str(err.value)
    assert '«Deployment plan» (customfield_10207)' in msg and '«Migrations» (customfield_10385)' in msg
    assert '«Time Spent» (timespent)' in msg and 'остановлено в «Developer Verification»' in msg
    assert [c[2]['transition']['id'] for c in calls if c[0] == 'POST'] == ['51', '61']
    assert state['cur'] == 'Developer Verification'


def test_issue_move_checks_required_before_first_post(monkeypatch):
    """Прямой переход требует полей — сверка до всякого POST, задача не тронута."""
    request, calls, state = _chain_api('Developer Verification', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    with pytest.raises(RuntimeError) as err:
        jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV)

    assert '«Migrations» (customfield_10385)' in str(err.value)
    assert [c for c in calls if c[0] == 'POST'] == [] and state['cur'] == 'Developer Verification'


def test_issue_move_time_spent_counts_as_time_field(monkeypatch):
    """Time Spent закрыт worklog-записью в update — поля экрана не требуются."""
    request, calls, state = _chain_api('Developer Verification', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    ok = jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV,
                                      fields={'customfield_10207': 'No', 'customfield_10385': 'No'},
                                      update={'worklog': [{'add': {'timeSpent': '4h'}}]})

    assert ok is True
    # поля отданы по id — имена не разбираются, но ADF-обёртка всё равно по метаданным поля
    assert [c[2]['transition']['id'] for c in calls if c[0] == 'POST'] == ['71']
    assert [c for c in calls if c[0] == 'POST'][-1][2]['fields']['customfield_10207'] \
        == jira_api.jira_api_text_adf('No')


def test_issue_move_true_when_already_in_target(monkeypatch):
    request, calls, _ = _chain_api('Ready for QA', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('CAS-1761', 'ready for qa', env=ENV) is True
    assert [c for c in calls if c[0] == 'POST'] == []


def test_issue_move_bfs_avoids_backward_shortcut(monkeypatch):
    """Кратчайший путь лежит через Backlog — BFS его не берёт и едет вперёд;
    workflow читается один раз, задача им не двигается."""
    workflow = _workflow([('In Progress', 'Backlog'), ('Backlog', 'Ready for QA'),
                          ('In Progress', 'Code Review'), ('Code Review', 'Developer Verification'),
                          ('Developer Verification', 'Ready for QA')])
    request, calls, state = _chain_api('In Progress', CHAIN, workflow=workflow)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    ok = jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV,
                                      fields={'Deployment plan': 'No', 'Migrations': 'No'},
                                      update={'worklog': [{'add': {'timeSpent': '4h'}}]})

    assert ok is True and state['cur'] == 'Ready for QA'
    assert [c for c in calls if c[1] == 'rest/api/3/workflow/search'].__len__() == 1
    assert [c[2]['transition']['id'] for c in calls if c[0] == 'POST'] == ['51', '61', '71']


def test_issue_move_false_when_only_backward_path(monkeypatch):
    """До цели только через Backlog — False, задача не тронута."""
    workflow = _workflow([('In Progress', 'Backlog'), ('Backlog', 'Ready for QA')])
    request, calls, state = _chain_api('In Progress', CHAIN, workflow=workflow)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV) is False
    assert [c for c in calls if c[0] == 'POST'] == [] and state['cur'] == 'In Progress'


def test_issue_move_greedy_dead_end_says_where_it_stopped(monkeypatch):
    """Вперёд из Code Review хода нет — RuntimeError с точкой остановки и списком путей."""
    chain = {'In Progress': [_t('51', 'Submit for Review', 'Code Review')],
             'Code Review': [_t('2', 'To Backlog', 'Backlog', 'new'),
                             _t('11', 'Ready for Dev', 'Ready for Dev', 'new')]}
    request, calls, state = _chain_api('In Progress', chain)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    with pytest.raises(RuntimeError) as err:
        jira_api.jira_api_issue_move('CAS-1761', 'Ready for QA', env=ENV)

    assert 'остановлено в «Code Review»' in str(err.value)
    assert 'In Progress → Code Review' in str(err.value) and 'Backlog, Ready for Dev' in str(err.value)
    assert state['cur'] == 'Code Review'


def test_issue_move_false_when_status_not_in_workflow(monkeypatch):
    """Статуса нет в workflow этого типа — False, задача не тронута."""
    request, calls, state = _chain_api('In Progress', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)

    assert jira_api.jira_api_issue_move('CAS-1761', "Won't Fix", env=ENV) is False
    assert [c for c in calls if c[0] == 'POST'] == [] and state['cur'] == 'In Progress'


def test_cli_move_sends_fields_and_time_spent(monkeypatch, capsys):
    """CLI move: имена полей → id, ADF-обёртка, worklog из --time-spent."""
    request, calls, state = _chain_api('In Progress', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'move', 'CAS-1761', 'Ready for QA',
                                      '--field', 'Deployment plan=No', '--field', 'Migrations=No',
                                      '--time-spent', '4h'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert 'CAS-1761' in out and 'Ready for QA' in out and state['cur'] == 'Ready for QA'
    last = [c[2] for c in calls if c[0] == 'POST'][-1]
    assert last['fields']['customfield_10385'] == jira_api.jira_api_text_adf('No')
    assert last['update'] == {'worklog': [{'add': {'timeSpent': '4h'}}]}


def test_cli_move_reports_when_status_not_in_workflow(monkeypatch, capsys):
    request, calls, _ = _chain_api('In Progress', CHAIN)
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'move', 'CAS-1761', "Won't Fix"])

    with pytest.raises(SystemExit) as err:
        jira_api._jira_main()

    assert "Won't Fix" in str(err.value) and 'Code Review' in str(err.value)
    assert [c for c in calls if c[0] == 'POST'] == []


# ── дописать абзацы в комментарий (ссылка на PDF в конец комментария с картинками) ──────

COMMENT_BODY = {'type': 'doc', 'version': 1, 'content': [
    {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'Старое тело.'}]},
    {'type': 'mediaSingle', 'attrs': {'layout': 'center'}, 'content': [
        {'type': 'media', 'attrs': {'type': 'file', 'id': 'uuid-old',
                                    'collection': '', 'alt': 'shot.png'}}]}]}
PDF_URL = 'https://site.test/secure/filedata/1012/1/report.pdf?oauth_consumer_key=k'


def _comment_api(comment=COMMENT_BODY, attached=(), updated=None):
    """Подмена `jira_api_request`: GET комментария — `comment`, PUT — `updated`; вложения —
    `attached` отдаёт подменённый `jira_api_attach` (без multipart и файлов)."""
    calls = []

    def request(method, path, body=None, env=None, **kw):
        calls.append((method, path, body))
        if method == 'GET':
            return {'id': '256359', 'body': comment}
        return updated if updated is not None else {'id': '256359'}

    def attach(key, paths, env=None):
        calls.append(('ATTACH', key, tuple(paths)))
        return list(attached)

    return request, attach, calls


def _put_doc(calls):
    """Документ ADF последнего PUT."""
    return [c for c in calls if c[0] == 'PUT'][-1][2]['body']


def test_comment_append_puts_old_body_plus_pdf_link(monkeypatch):
    """Тело комментария остаётся узел в узел, после него — абзац со ссылкой на content URL PDF."""
    request, attach, calls = _comment_api(
        attached=[{'id': '1012', 'filename': 'report.pdf', 'content': PDF_URL}])
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach', attach)

    got = jira_api.jira_api_comment_append('TIER-1635', '256359', 'Отчёт: [^report.pdf]',
                                           paths=['/tmp/report.pdf'], env=ENV)

    assert got == {'id': '256359'}
    assert ('ATTACH', 'TIER3-1635', ('/tmp/report.pdf',)) in calls  # ключ — через алиасы
    assert calls[1][:2] == ('GET', 'rest/api/3/issue/TIER3-1635/comment/256359')
    doc = _put_doc(calls)
    assert doc['content'][:2] == COMMENT_BODY['content']  # старое тело не тронуто
    assert doc['content'][2:] == [{'type': 'paragraph', 'content': [
        {'type': 'text', 'text': 'Отчёт: '},
        {'type': 'text', 'text': 'report.pdf',
         'marks': [{'type': 'link', 'attrs': {'href': PDF_URL}}]}]}]


def test_comment_append_without_paths_edits_body_in_place(monkeypatch):
    """Без файлов — только GET/PUT, пустая строка в тексте даёт второй абзац."""
    request, attach, calls = _comment_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach', attach)

    jira_api.jira_api_comment_append('CAS-1', '7', 'Раз.\n\nДва.', env=ENV)

    assert [c for c in calls if c[0] == 'ATTACH'] == []
    doc = _put_doc(calls)
    assert [n['type'] for n in doc['content']] == ['paragraph', 'mediaSingle',
                                                   'paragraph', 'paragraph']
    assert doc['content'][3]['content'][0]['text'] == 'Два.'


def test_comment_append_image_placeholder_uses_fresh_media(monkeypatch):
    """`!имя!` добавленного текста — картинка из загруженного в этом вызове файла."""
    request, attach, calls = _comment_api(
        attached=[{'id': '2001', 'filename': 'fix.png', 'content': 'https://site.test/c/2001'}])
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach', attach)
    monkeypatch.setattr(jira_api, 'jira_api_media_id',
                        lambda att_id, env=None: f'uuid-{att_id}')

    jira_api.jira_api_comment_append('CAS-1', '7', 'После фикса:\n\n!fix.png!',
                                     paths=['fix.png'], env=ENV)

    doc = _put_doc(calls)
    assert '!fix.png!' not in str(doc)
    assert doc['content'][-1]['content'][0]['attrs']['id'] == 'uuid-2001'


def test_comment_append_missing_placeholder_raises_before_publish(monkeypatch):
    """[^файл] в тексте, файла не приложили — RuntimeError, задача не тронута ни разу."""
    request, attach, calls = _comment_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach',
                        lambda *a, **kw: pytest.fail(' attach до сверки имён не идёт'))

    with pytest.raises(RuntimeError, match='gone.pdf'):
        jira_api.jira_api_comment_append('CAS-1', '7', '[^gone.pdf]', paths=['other.pdf'], env=ENV)
    assert calls == []


def test_text_adf_file_placeholder_without_links_stays_text():
    """`[^файл]` без links — буквальный текст, а не битая ссылка; с links — ссылка на URL."""
    plain = jira_api.jira_api_text_adf('См. [^report.pdf]')
    nodes = plain['content'][0]['content']
    assert ''.join(n['text'] for n in nodes) == 'См. [^report.pdf]'
    assert all('marks' not in n for n in nodes)  # ни одной ссылки в никуда

    doc = jira_api.jira_api_text_adf('См. [^report.pdf]', links={'report.pdf': PDF_URL})
    assert doc['content'][0]['content'][1] == {'type': 'text', 'text': 'report.pdf',
                                               'marks': [{'type': 'link', 'attrs': {'href': PDF_URL}}]}


def test_text_adf_file_placeholder_keeps_mention_link_and_code():
    """Новая альтернатива не сломала старые: mention, [текст](url), `код` и голый URL — как были."""
    line = '[~accountid:u-1|Ваня] [доки](https://site.test/d) `cmd` https://site.test/x'
    nodes = jira_api.jira_api_text_adf(line)['content'][0]['content']
    assert nodes[0] == {'type': 'mention', 'attrs': {'id': 'u-1', 'text': '@Ваня'}}
    assert nodes[2]['marks'][0]['attrs']['href'] == 'https://site.test/d'
    assert nodes[4]['marks'][0]['type'] == 'code'
    assert nodes[6]['marks'][0]['attrs']['href'] == 'https://site.test/x'


def test_cli_comment_append_uses_attach_and_puts(monkeypatch, capsys):
    """CLI `comment KEY TEXT --append ID --attach file`: ключ — через алиасы, PUT на id, id в выводе."""
    request, attach, calls = _comment_api(
        attached=[{'id': '1012', 'filename': 'report.pdf', 'content': PDF_URL}])
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_attach', attach)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'comment', 'TIER-1635',
                                      'Итог: [^report.pdf]', '--append', '256359',
                                      '--attach', '/tmp/report.pdf'])

    jira_api._jira_main()

    out = capsys.readouterr().out
    assert 'комментарий 256359' in out and 'TIER3-1635' in out
    assert _put_doc(calls)['content'][-1]['content'][1]['marks'][0]['attrs']['href'] == PDF_URL


def test_cli_comment_edit_and_append_are_exclusive(monkeypatch, capsys):
    """--edit и --append вместе — отказ argparse (код 2), ни одного запроса."""
    request, attach, calls = _comment_api()
    monkeypatch.setattr(jira_api, 'jira_api_request', request)
    monkeypatch.setattr(jira_api, 'jira_api_env', lambda root='.': ENV)
    monkeypatch.setattr(sys, 'argv', ['jira_.jira_api', 'comment', 'CAS-1', 'текст',
                                      '--edit', '1', '--append', '2'])

    with pytest.raises(SystemExit) as gone:
        jira_api._jira_main()

    assert gone.value.code == 2 and calls == []
