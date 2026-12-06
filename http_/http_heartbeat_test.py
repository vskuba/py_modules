"""Тесты heartbeat: настройка, отбор cookie, вердикты online/offline/error — офлайн, шаг подменён."""
import asyncio

import httpx
import pytest

import http_.http_heartbeat as hb
from http_.http_heartbeat import (http_heartbeat_check, http_heartbeat_client,
                                  http_heartbeat_cookies, http_heartbeat_ready,
                                  http_heartbeat_send, http_heartbeat_send_many)

CONFIG = {
    'base': 'https://site.test',
    'beat': {'path': '/beat', 'body': 'mode=online'},
    'alive': [{'path': '/state', 'auth_field': 'auth'}],
    'unread': {'path': '/stats', 'method': 'GET', 'field': 'unreadMail'},
}
COOKIES = {'sid': '1'}


class _Resp:
    def __init__(self, status=200, payload=None, text=''):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


def _step_responder(monkeypatch, by_path, seen=None):
    """Подмена шага: ответ по `path` шага; отсутствующий path — 200 пусто."""
    async def fake(client, config, step, cookies, values=None):
        if seen is not None:
            seen.append(step.get('path'))
        return by_path.get(step.get('path'), _Resp())

    monkeypatch.setattr(hb, 'http_heartbeat_step_call', fake)


# ————— настройка —————

def test_ready_needs_base_and_a_step():
    assert http_heartbeat_ready({'base': 'https://x', 'beat': {'path': '/b'}}) is True
    assert http_heartbeat_ready({'base': 'https://x', 'alive': [{'path': '/a'}]}) is True
    assert http_heartbeat_ready({'beat': {'path': '/b'}}) is False      # некуда идти
    assert http_heartbeat_ready({'base': 'https://x'}) is False          # куда идти есть, зачем — нет
    assert http_heartbeat_ready(None) is False


def test_ready_empty_alive_list_is_not_ready():
    assert http_heartbeat_ready({'base': 'https://x', 'alive': []}) is False


# ————— отбор cookie по домену —————

def test_cookies_filters_by_site_domain():
    state = {'cookies': [
        {'domain': '.site.com', 'name': 'sid', 'value': '1'},
        {'domain': 'www.site.com', 'name': 'w', 'value': '2'},
        {'domain': 'cdn.other.com', 'name': 'x', 'value': '3'},
    ]}
    assert http_heartbeat_cookies(state, 'https://www.site.com/lk') == {'sid': '1', 'w': '2'}


def test_cookies_needs_base_or_no_state():
    assert http_heartbeat_cookies({'cookies': [{'domain': 'site.com', 'name': 'a', 'value': '1'}]},
                                  '') == {}                             # нечего фильтровать — тихо
    assert http_heartbeat_cookies({}, 'https://site.com') == {}
    assert http_heartbeat_cookies({'cookies': None}, 'https://site.com') == {}


def test_cookies_base_without_scheme_works():
    state = {'cookies': [{'domain': '.site.com', 'name': 's', 'value': 'v'}]}
    assert http_heartbeat_cookies(state, 'site.com/lk') == {'s': 'v'}


# ————— send —————

def test_send_needs_beat_and_cookies():
    assert asyncio.run(http_heartbeat_send(None, {}, CONFIG)) is False            # нет cookie
    assert asyncio.run(http_heartbeat_send(None, COOKIES, {'base': 'https://x'})) is False  # нет beat


def test_send_true_and_swallows_errors(monkeypatch):
    _step_responder(monkeypatch, {})
    assert asyncio.run(http_heartbeat_send(None, COOKIES, CONFIG)) is True

    async def boom(*a, **kw):
        raise httpx.ConnectError('site down')

    monkeypatch.setattr(hb, 'http_heartbeat_step_call', boom)
    assert asyncio.run(http_heartbeat_send(None, COOKIES, CONFIG)) is False   # помеха — пропуск, не исход


# ————— check: три исхода —————

def test_check_without_cookies_is_offline(monkeypatch):
    _step_responder(monkeypatch, {})
    out = asyncio.run(http_heartbeat_check(None, {}, CONFIG))
    assert out['status'] == 'offline' and 'cookie' in out['error']
    assert out['unread'] == -1                       # не спрашивали — не ноль


def test_check_online_counts_unread(monkeypatch):
    _step_responder(monkeypatch, {'/state': _Resp(payload={'auth': 'live'}),
                                  '/stats': _Resp(payload={'unreadMail': 7})})
    out = asyncio.run(http_heartbeat_check(None, COOKIES, CONFIG))
    assert out['status'] == 'online'
    assert out['unread'] == 7
    assert out['ms'] >= 0 and out['error'] == ''


def test_check_beat_done_but_login_dropped_is_offline(monkeypatch):
    seen = []
    _step_responder(monkeypatch, {'/state': _Resp(payload={'auth': ''})}, seen)
    out = asyncio.run(http_heartbeat_check(None, COOKIES, CONFIG))
    assert out['status'] == 'offline' and 'не признал' in out['error']
    assert '/beat' in seen                           # «я здесь» ушёл и так — счётчик не сбрасывается
    assert '/stats' not in seen                      # счётчик мёртвого входа не снимают


def test_check_any_alive_step_that_passes_means_online(monkeypatch):
    config = dict(CONFIG)
    config['alive'] = [{'path': '/dead'}, {'path': '/state', 'ok_mark': '//OK'}]
    _step_responder(monkeypatch, {'/dead': _Resp(status=404),
                                  '/state': _Resp(text='//OK')})
    out = asyncio.run(http_heartbeat_check(None, COOKIES, config))
    assert out['status'] == 'online'                 # отказ одной кабинной ручки ничего не решает


def test_check_without_alive_config_beat_alone_keeps_online(monkeypatch):
    config = {'base': 'https://site.test', 'beat': {'path': '/beat'}}
    _step_responder(monkeypatch, {})
    assert asyncio.run(http_heartbeat_check(None, COOKIES, config))['status'] == 'online'


def test_check_unread_non_numeric_is_minus_one(monkeypatch):
    _step_responder(monkeypatch, {'/state': _Resp(payload={'auth': 'x'}),
                                  '/stats': _Resp(payload={'unreadMail': 'N/A'})})
    out = asyncio.run(http_heartbeat_check(None, COOKIES, CONFIG))
    assert out['status'] == 'online' and out['unread'] == -1


def test_check_site_unreachable_is_error_not_offline(monkeypatch):
    async def boom(*a, **kw):
        raise httpx.ConnectTimeout('site is silent')

    monkeypatch.setattr(hb, 'http_heartbeat_step_call', boom)
    out = asyncio.run(http_heartbeat_check(None, COOKIES, CONFIG))
    assert out['status'] == 'error'
    assert 'ConnectTimeout' in out['error']


def test_check_error_text_capped():
    out = hb._result('error', error='x' * 900)
    assert len(out['error']) == 500 and set(out) == {'status', 'unread', 'error', 'ms'}


# ————— массовый обход —————

def test_send_many_answers_every_session(monkeypatch):
    async def fake_send(client, cookies, config, values=None):
        return bool(cookies)                      # с cookie держим, без — не держим

    monkeypatch.setattr(hb, 'http_heartbeat_send', fake_send)
    out = asyncio.run(http_heartbeat_send_many(None, {'a': {'sid': '1'}, 'b': {}},
                                               {'base': 'https://x', 'beat': {'path': '/b'}}))
    assert out == {'a': True, 'b': False}


def test_send_many_isolated_failure_keeps_others(monkeypatch):
    async def fake_send(client, cookies, config, values=None):
        if cookies.get('bad'):
            raise RuntimeError('сбой на ровном месте')
        return True

    monkeypatch.setattr(hb, 'http_heartbeat_send', fake_send)
    out = asyncio.run(http_heartbeat_send_many(None, {'ok': {'sid': '1'}, 'x': {'bad': 1}},
                                               {'base': 'https://x', 'beat': {'path': '/b'}}))
    assert out == {'ok': True, 'x': False}


def test_send_many_empty_is_empty():
    assert asyncio.run(http_heartbeat_send_many(None, {}, CONFIG)) == {}


# ————— общий клиент —————

def test_client_carries_browser_ua_and_no_shared_cookies():
    client = http_heartbeat_client(proxy='http://1.2.3.4:8080')
    assert client.headers['user-agent'] == hb.HTTP_HEARTBEAT_UA
    assert dict(client.cookies) == {}                # cookie на запрос, клиент общий
    asyncio.run(client.aclose())
