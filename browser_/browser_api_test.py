"""Тесты HTTP-API сессий: схема тела, токен, коды ошибок ручек — офлайн.

Пул подменён, FastAPI-сервер не поднимается: валидаторы pydantic зовутся напрямую,
ручки — через `asyncio.run` подставными функциями пула. Проверяется контракт:
какой код отвечает ручка на каждую известную поломку.
"""
import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import browser_.browser_api as api
import browser_.browser_cookie as cookie_mod


# ————— схема тела: разбор и отбор url —————

def test_create_url_stripped_and_optional():
    assert api.BrowserSessionCreate(url='  https://a.b/x  ').url == 'https://a.b/x'
    assert api.BrowserSessionCreate(url='   ').url == ''
    assert api.BrowserSessionCreate(url='').url == ''


@pytest.mark.parametrize('bad', ['ftp://a.b', 'a.b/x', 'HTTPS://a.b', '//a.b'])
def test_create_rejects_non_http_url(bad):
    """Чужая схема — отказ: без неё `goto` уехал бы на file:// или в относительный путь."""
    with pytest.raises(ValidationError):
        api.BrowserSessionCreate(url=bad)


def test_goto_url_required_but_create_optional():
    """Один и тот же разбор: у создания пусто законно, у goto — нет."""
    with pytest.raises(ValidationError):
        api.BrowserSessionGoto(url='')

    assert api.BrowserSessionGoto(url='https://a.b').url == 'https://a.b'


@pytest.mark.parametrize('value', list(api.BROWSER_API_WAIT_UNTIL))
def test_goto_accepts_known_wait_until(value):
    assert api.BrowserSessionGoto(url='https://a.b', wait_until=value).wait_until == value


def test_goto_rejects_unknown_wait_until_and_bad_timeout():
    with pytest.raises(ValidationError):
        api.BrowserSessionGoto(url='https://a.b', wait_until='everything')
    with pytest.raises(ValidationError):
        api.BrowserSessionGoto(url='https://a.b', timeout_ms=999)
    with pytest.raises(ValidationError):
        api.BrowserSessionGoto(url='https://a.b', timeout_ms=180001)


def test_create_bounds_on_fields():
    with pytest.raises(ValidationError):
        api.BrowserSessionCreate(site_id=-1)
    with pytest.raises(ValidationError):
        api.BrowserSessionCreate(proxy='p' * 501)
    with pytest.raises(ValidationError):
        api.BrowserSessionCreate(name='н' * 101)


# ————— токен —————

def test_token_absent_means_no_check(monkeypatch):
    monkeypatch.setattr(api, 'BROWSER_API_TOKEN', '')

    asyncio.run(api.browser_api_token_check('что угодно'))


def test_token_rejects_wrong_header(monkeypatch):
    monkeypatch.setattr(api, 'BROWSER_API_TOKEN', 'секрет')

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_token_check('неверный'))
    assert e.value.status_code == 401

    asyncio.run(api.browser_api_token_check('секрет'))


# ————— ручки: коды на известные поломки —————

def test_health_reports_pool(monkeypatch):
    monkeypatch.setattr(api, 'browser_pool_stat', lambda: {'sessions': 2})

    assert asyncio.run(api.browser_api_health()) == {'status': 'ok', 'pool': {'sessions': 2}}


def test_session_list_carries_memory_and_total(monkeypatch):
    monkeypatch.setattr(api, 'browser_pool_session_list', lambda: [{'session_id': 's1'}])
    monkeypatch.setattr(api, 'browser_pool_stat', lambda: {'limit': 25})
    monkeypatch.setattr(api, 'browser_memory_stat', lambda: {'rss_mb': 1})

    answer = asyncio.run(api.browser_api_session_list())

    assert answer['total'] == 1 and answer['pool']['limit'] == 25


def test_create_full_proxy_fields_reach_pool(monkeypatch):
    seen = {}

    async def _open(**kwargs):
        seen.update(kwargs)
        return {'session_id': 's1'}

    monkeypatch.setattr(api, 'browser_pool_session_open', _open)
    body = api.BrowserSessionCreate(url='https://a.b', proxy='socks5://u:p@h:1080',
                                    user_agent='UA', extra_headers={'Accept-Language': 'ru'})

    answer = asyncio.run(api.browser_api_session_create(body))

    assert answer == {'session': {'session_id': 's1'}}
    assert seen['proxy'] == 'socks5://u:p@h:1080' and seen['user_agent'] == 'UA'


def test_state_name_loads_saved_login(monkeypatch):
    """`state_name` — ленивое чтение файла; то, что в файле, уезжает в пул телом."""
    monkeypatch.setattr(cookie_mod, 'browser_cookie_state_load',
                        lambda name: {'cookies': [{'name': 'sid', 'value': '1'}]})
    seen = {}

    async def _open(**kwargs):
        seen.update(kwargs)
        return {'session_id': 's1'}

    monkeypatch.setattr(api, 'browser_pool_session_open', _open)

    asyncio.run(api.browser_api_session_create(api.BrowserSessionCreate(state_name='проба')))

    assert seen['storage_state']['cookies'][0]['name'] == 'sid'


def test_state_name_missing_is_404_not_500(monkeypatch):
    monkeypatch.setattr(cookie_mod, 'browser_cookie_state_load', lambda name: {})

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_create(api.BrowserSessionCreate(state_name='нет')))
    assert e.value.status_code == 404


def test_state_name_bad_file_is_422(monkeypatch):
    """Имя файла разобралось с ошибкой — это вина запроса (422), не сервиса."""
    def _boom(name):
        raise ValueError('имя состояния входа пусто')

    monkeypatch.setattr(cookie_mod, 'browser_cookie_state_load', _boom)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_create(api.BrowserSessionCreate(state_name='...')))
    assert e.value.status_code == 422


def test_explicit_storage_state_wins_over_state_name(monkeypatch):
    called = []
    monkeypatch.setattr(cookie_mod, 'browser_cookie_state_load',
                        lambda name: called.append(name))

    async def _open(**kwargs):
        return {'session_id': 's1'}

    monkeypatch.setattr(api, 'browser_pool_session_open', _open)
    body = api.BrowserSessionCreate(state_name='лишнее', storage_state={'cookies': []})

    asyncio.run(api.browser_api_session_create(body))

    assert called == []


def test_create_limits_conflict_is_409(monkeypatch):
    async def _open(**kwargs):
        raise RuntimeError('достигнут предел страниц')

    monkeypatch.setattr(api, 'browser_pool_session_open', _open)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_create(api.BrowserSessionCreate()))
    assert e.value.status_code == 409


def test_create_broken_goto_is_502(monkeypatch):
    """Переход при открытии умер — 502 с причиной, как на отдельном `/goto`."""
    async def _open(**kwargs):
        raise ConnectionError('хост не открылся')

    monkeypatch.setattr(api, 'browser_pool_session_open', _open)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_create(api.BrowserSessionCreate()))
    assert e.value.status_code == 502 and 'хост' in e.value.detail


def test_delete_forgets_thumb_even_if_session_was_gone(monkeypatch):
    forgets = []
    monkeypatch.setattr(api, 'browser_thumb_forget', forgets.append)

    async def _close(sid):
        return False

    monkeypatch.setattr(api, 'browser_pool_session_close', _close)

    assert asyncio.run(api.browser_api_session_delete('s1')) == {'session_id': 's1',
                                                                 'closed': False}
    assert forgets == ['s1']


@pytest.mark.parametrize('raises, code', [(KeyError('x'), 404), (RuntimeError('занята'), 409)])
def test_goto_maps_pool_errors(monkeypatch, raises, code):
    async def _goto(sid, url, wait_until='', timeout_ms=0):
        raise raises

    monkeypatch.setattr(api, 'browser_pool_session_goto', _goto)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_goto('s1', api.BrowserSessionGoto(url='https://a')))
    assert e.value.status_code == code


def test_goto_content_failure_is_502_with_reason(monkeypatch):
    async def _goto(sid, url, wait_until='', timeout_ms=0):
        raise TimeoutError('60000ms exceeded')

    monkeypatch.setattr(api, 'browser_pool_session_goto', _goto)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_goto('s1', api.BrowserSessionGoto(url='https://a')))
    assert e.value.status_code == 502 and '60000ms exceeded' in e.value.detail


def test_thumb_missing_session_is_404(monkeypatch):
    async def _get(sid, fresh=False):
        raise KeyError(sid)

    monkeypatch.setattr(api, 'browser_thumb_get', _get)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_thumb('нет'))
    assert e.value.status_code == 404


def test_storage_state_missing_session_is_404(monkeypatch):
    async def _state(sid):
        raise KeyError(sid)

    monkeypatch.setattr(api, 'browser_pool_storage_state', _state)

    with pytest.raises(HTTPException) as e:
        asyncio.run(api.browser_api_session_storage_state('нет'))
    assert e.value.status_code == 404
