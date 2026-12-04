"""Тесты аргумента `base` — офлайн: транспорт подменён записывателем адресов."""
import asyncio

import pytest

import browser_.browser_upstream as upstream
import browser_.browser_session as session
import browser_.browser_proxy as proxy_mod
import browser_.scenario.browser_scenario_store as store


class _Response:
    status_code = 200
    content = b'{"session": {"session_id": "s1"}}'

    def json(self):
        return {'session': {'session_id': 's1'}}


class _Client:
    """Подмена `httpx.AsyncClient`: вместо сети — список адресов походов."""

    seen = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, json=None, headers=None):
        _Client.seen.append((method, url))
        return _Response()


@pytest.fixture
def transport(monkeypatch):
    _Client.seen = []
    monkeypatch.setattr(upstream.httpx, 'AsyncClient', _Client)
    return _Client.seen


def test_без_base_адрес_модульный(transport):
    asyncio.run(upstream.browser_upstream_request('GET', '/browser/session'))

    assert transport == [('GET', upstream.BROWSER_UPSTREAM_URL + '/browser/session')]


def test_base_меняет_один_запрос(transport):
    asyncio.run(upstream.browser_upstream_request(
        'GET', '/browser/session', base='http://manual:8000'))

    assert transport == [('GET', 'http://manual:8000/browser/session')]


def test_кадр_и_закрытие_несут_base(transport):
    asyncio.run(session.browser_session_shot('s1', base='http://manual:8000'))
    asyncio.run(session.browser_session_close('s1', base='http://manual:8000'))

    assert ('POST', 'http://manual:8000/browser/session/s1/capture') in transport
    assert ('DELETE', 'http://manual:8000/browser/session/s1') in transport


def test_base_молча_умолчает(transport):
    """Вызов без `base` — ровно прежний адрес: вызывающие не заметили правки."""
    asyncio.run(session.browser_session_close('s1'))

    assert transport == [('DELETE', upstream.BROWSER_UPSTREAM_URL + '/browser/session/s1')]


def test_проверка_выхода_всем_походом_идёт_в_base(transport):
    """Открытие, переход и закрытие проверки — все в один контейнер, не пополам."""
    asyncio.run(proxy_mod.browser_proxy_reach('http://p:1', 'https://site/x',
                                             base='http://manual:8000'))

    assert [url for _, url in transport] == [
        'http://manual:8000/browser/session',
        'http://manual:8000/browser/session/s1/goto',
        'http://manual:8000/browser/session/s1',
    ]


def test_прогон_сценария_несёт_base(transport, monkeypatch):
    async def _no_journal(run_id, result):
        return 7

    monkeypatch.setattr(store, '_run_save', _no_journal)

    answer = asyncio.run(store.browser_scenario_execute(
        {'id': 5, 'name': 'x', 'steps': '[{"action": "wait_ms", "value": "1"}]',
         'status': 'active'},
        base='http://manual:8000'))

    assert transport == [('POST', 'http://manual:8000/browser/scenario/run')]
    assert answer['run_id'] == 7
