"""Тесты перевода задачи в соседний статус; HTTP подменён (`jira_api_request`), сеть не нужна."""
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
