"""Тесты прокси-разбора: формы строк, экранирование, анонимность, маскировка — офлайн."""
import asyncio

import httpx
import pytest

import http_.http_proxy as mod
from http_.http_proxy import (http_proxy_anonymity, http_proxy_check, http_proxy_country,
                              http_proxy_direct_ip, http_proxy_hide, http_proxy_parse,
                              http_proxy_reach, http_proxy_url, http_proxy_ws_url)

# ————— разбор строки провайдера: обе формы и отказы —————

def test_parse_full_url_form():
    got = http_proxy_parse('socks5://user:pass@host.example:1080')
    assert got == {'scheme': 'socks5', 'host': 'host.example', 'port': 1080,
                   'username': 'user', 'password': 'pass'}


def test_parse_scheme_case_is_normalized():
    assert http_proxy_parse('SOCKS5H://h:1080')['scheme'] == 'socks5h'


def test_parse_short_form_defaults_to_http():
    got = http_proxy_parse('host.example:1080:user:pass')
    assert (got['scheme'], got['host'], got['port']) == ('http', 'host.example', 1080)
    assert (got['username'], got['password']) == ('user', 'pass')


def test_parse_short_form_password_may_hold_colons():
    """Разрез по первым двум двоеточиям: пароль с двоеточиями не режется."""
    assert http_proxy_parse('host:1080:user:p:a:ss')['password'] == 'p:a:ss'


def test_parse_short_form_at_in_password_stays_password():
    """`host:1080:user:p@ss` — провайдер не URL; после `@` не хост:порт, значит `@` в пароле."""
    got = http_proxy_parse('host:1080:user:p@ss')
    assert (got['host'], got['port'], got['password']) == ('host', 1080, 'p@ss')


def test_parse_url_form_at_in_password_percent_encoded():
    """В URL-форме `@` в пароле обязан быть `%40`, иначе `@` считается разделителем."""
    got = http_proxy_parse('http://user:p%40ss@host:8080')
    assert (got['host'], got['port'], got['username']) == ('host', 8080, 'user')
    assert got['password'] == 'p%40ss'               # как в строке: экранирует http_proxy_url


def test_parse_user_without_password():
    got = http_proxy_parse('http://user@host:8080')
    assert (got['username'], got['password']) == ('user', '')


def test_parse_refuses_garbage():
    for raw, why in [('', 'пустая'), ('host:abc', 'не разобрать'), ('a:b:c', 'непонятная'),
                     ('ftp://h:21', 'схема'), ('198.51.100.7', 'не разобрать')]:
        with pytest.raises(ValueError, match=why):
            http_proxy_parse(raw)


# ————— сборка url: экранирование то, что parse не переваривает иначе —————

def test_url_escapes_confusing_chars():
    got = http_proxy_url('http', 'host', 1080, 'user@x', 'p:1')
    assert got == 'http://user%40x:p%3A1@host:1080'
    again = http_proxy_parse(got)                    # собранное обязано читаться обратно
    assert (again['host'], again['port'], again['username']) == ('host', 1080, 'user%40x')


def test_url_without_auth_has_no_at():
    assert http_proxy_url('socks5', 'h', 1080) == 'socks5://h:1080'


def test_url_refuses_unknown_scheme():
    with pytest.raises(ValueError, match='схема'):
        http_proxy_url('ftp', 'h', 21)


# ————— маскировка и ws-адрес —————

def test_hide_covers_password_but_keeps_shape():
    assert http_proxy_hide('http://u:p@host:1080') == 'http://u:•••@host:1080'
    assert http_proxy_hide('http://u@host:1080') == 'http://u@host:1080'   # прятать нечего
    assert http_proxy_hide('http://host:8080') == 'http://host:8080'


def test_ws_url_unquotes_auth_for_proxyless_ws():
    """%40/%3A разворачиваются: браузер в ws:// сам ничего не экранирует."""
    assert http_proxy_ws_url('http://user:p%40ss%3Aword@h:8080') == 'http://user:p@ss:word@h:8080'
    assert http_proxy_ws_url('http://h:8080') == 'http://h:8080'
    assert http_proxy_ws_url('') == ''


# ————— внутренние решалки —————

def test_host_port_reads_shape_without_building_parts():
    assert mod._host_port('host:8080') and mod._host_port('http://h:80')
    assert not mod._host_port('host:abc') and not mod._host_port('ss') and not mod._host_port('')


def test_leak_find_names_our_own_address_only():
    """Заголовок с НАШИМ адресом — leak; просто чужой заголовок — знак посредника, не leak."""
    leak, marks = mod._leak_find({'x-forwarded-for': '198.51.100.7', 'via': '1.1 p'}, '198.51.100.7')
    assert (leak, marks) == ('x-forwarded-for', ['via'])
    assert mod._leak_find({'via': '1.1 p'}, '198.51.100.7') == ('', ['via'])
    assert mod._leak_find({}, '') == ('', [])        # без своего адреса leak искать нечем


def test_why_prefers_exception_text_and_maps_silent_types():
    assert mod._why(httpx.ConnectTimeout('')) == 'прокси не ответил вовремя'
    assert mod._why(httpx.ConnectError('refused')) == 'до прокси не достучаться: refused'
    long_why = mod._why(RuntimeError('x' * 500))
    assert long_why.startswith('RuntimeError:') and len(long_why) == 200   # годится в колонку БД


def test_fail_shape_matches_success():
    assert set(mod._fail('oops', 0.0)) == {'ok', 'ip', 'country', 'ms', 'error'}


# ————— фальшивый httpx-клиент —————

class _Client:
    _replies, calls = [], []

    def __init__(self, **kwargs):
        _Client.calls.append(('init', kwargs))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        _Client.calls.append(('get', url))
        return self._next()

    async def post(self, url, json=None):
        _Client.calls.append(('post', url, json))
        return self._next()

    def _next(self):
        reply = _Client._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class _Resp:
    def __init__(self, payload=None, body=b'', status=200):
        self._payload, self.content, self.status_code = payload, body, status
        self.text = body.decode('utf-8', 'replace')

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError('boom', request=httpx.Request('GET', 'https://x.test'),
                                        response=httpx.Response(self.status_code))

    def json(self):
        if self._payload is None:
            raise ValueError('не JSON')
        return self._payload


@pytest.fixture
def fake_http(monkeypatch):
    def start(*replies):
        _Client._replies, _Client.calls = list(replies), []
        monkeypatch.setattr(mod.httpx, 'AsyncClient', _Client)
        return _Client
    return start


# ————— check: сервис определяет нас по-разному —————

def test_check_success_strips_ip_and_country(fake_http):
    fake_http(_Resp(payload={'ip': ' 203.0.113.9 ', 'country': ' ua'}))
    got = asyncio.run(http_proxy_check('http://u:p@h:8080'))
    assert got['ok'] and got['ip'] == '203.0.113.9' and got['country'] == 'UA'
    assert got['error'] == ''
    assert _Client.calls[0][1]['proxy'] == 'http://u:p@h:8080'   # прокси в клиент, не в запрос


def test_check_direct_has_no_proxy(fake_http):
    fake_http(_Resp(payload={'ip': '1.2.3.4'}))
    asyncio.run(http_proxy_check(''))
    assert _Client.calls[0][1]['proxy'] is None


def test_check_service_without_ip_is_error(fake_http):
    fake_http(_Resp(payload={'hostname': 'x'}))
    got = asyncio.run(http_proxy_check('http://h:8080'))
    assert not got['ok'] and 'не назвала адрес' in got['error']


def test_check_answer_not_json(fake_http):
    fake_http(_Resp(body=b'<html>'))
    assert 'не похож' in asyncio.run(http_proxy_check('http://h:8080'))['error']


def test_check_proxy_silent_is_timeout(fake_http):
    fake_http(httpx.ConnectTimeout(''))
    got = asyncio.run(http_proxy_check('http://h:8080'))
    assert not got['ok'] and got['error'] == 'прокси не ответил вовремя'


def test_check_socks_without_socksio(fake_http, monkeypatch):
    """ImportError из httpx — подсказка про `httpx[socks]`, а не «загадка»."""
    fake_http(ImportError('using socks:// proxies requires'))
    assert 'httpx[socks]' in asyncio.run(http_proxy_check('socks5://h:1080'))['error']


# ————— прямой адрес: кэш на 10 минут —————

def _cache_off(monkeypatch, reply):
    monkeypatch.setattr(mod, '_direct', {'ip': '', 'country': '', 'at': 0.0})
    calls = []

    async def fake_check(url='', **kw):
        calls.append(url)
        return reply

    monkeypatch.setattr(mod, 'http_proxy_check', fake_check)
    return calls


def test_direct_ip_caches_success(monkeypatch):
    calls = _cache_off(monkeypatch, {'ok': True, 'ip': '198.51.100.7', 'country': 'PL'})
    assert asyncio.run(http_proxy_direct_ip())['ip'] == '198.51.100.7'
    assert asyncio.run(http_proxy_direct_ip())['country'] == 'PL'
    assert len(calls) == 1                                  # второй раз — из кэша
    asyncio.run(http_proxy_direct_ip(force=True))
    assert len(calls) == 2                                  # force — мимо кэша


def test_direct_ip_failure_not_cached(monkeypatch):
    calls = _cache_off(monkeypatch, {'ok': False, 'ip': '', 'country': '', 'error': 'timeout'})
    assert not asyncio.run(http_proxy_direct_ip())['ok']
    asyncio.run(http_proxy_direct_ip())
    assert len(calls) == 2                                  # провал не кэшируем


# ————— достижимость сайта через прокси —————

def test_reach_redirect_counts_as_reachable(fake_http):
    fake_http(_Resp(status=302, body=b'x' * 10))
    got = asyncio.run(http_proxy_reach('http://h:8080', 'https://site.test'))
    assert got['ok'] and got['status'] == 302 and got['bytes'] == 10


def test_reach_429_is_blocked(fake_http):
    fake_http(_Resp(status=429, body=b'slow down'))
    got = asyncio.run(http_proxy_reach('http://h:8080', 'https://site.test'))
    assert not got['ok'] and '429' in got['error']


def test_reach_failure_names_reason(fake_http):
    fake_http(httpx.ConnectError('refused'))
    got = asyncio.run(http_proxy_reach('http://h:8080', 'https://site.test'))
    assert got['status'] == 0 and 'не достучаться' in got['error']


# ————— анонимность: решение по заголовкам, а не по одному origin —————

def test_anonymity_needs_proxy_address():
    got = asyncio.run(http_proxy_anonymity(''))
    assert not got['ok'] and 'не задан' in got['error'] and got['anonymity'] == ''


def test_anonymity_transparent_when_own_address_shines(fake_http):
    """Прокси выходит чужим адресом, но шлёт `X-Forwarded-For` с нашим — сайт увидит нас."""
    fake_http(_Resp(payload={'origin': '203.0.113.5',
                             'headers': {'x-forwarded-for': '198.51.100.7'}}))
    got = asyncio.run(http_proxy_anonymity('http://h:8080', direct_ip='198.51.100.7'))
    assert got['ok'] and got['anonymity'] == 'transparent' and got['leak'] == 'x-forwarded-for'


def test_anonymity_transparent_when_origin_is_ours(fake_http):
    fake_http(_Resp(payload={'origin': '198.51.100.7', 'headers': {}}))
    got = asyncio.run(http_proxy_anonymity('http://h:8080', direct_ip='198.51.100.7'))
    assert got['anonymity'] == 'transparent' and got['leak'] == 'origin'


def test_anonymity_anonymous_when_proxy_marks_itself(fake_http):
    fake_http(_Resp(payload={'origin': '203.0.113.5', 'headers': {'via': '1.1 proxy'}}))
    got = asyncio.run(http_proxy_anonymity('http://h:8080', direct_ip='198.51.100.7'))
    assert got['anonymity'] == 'anonymous' and got['marks'] == ['via']


def test_anonymity_elite_when_silent(fake_http):
    fake_http(_Resp(payload={'origin': '203.0.113.5', 'headers': {}}))
    assert asyncio.run(http_proxy_anonymity('http://h:8080',
                                            direct_ip='198.51.100.7'))['anonymity'] == 'elite'


def test_anonymity_failure_has_no_verdict(fake_http):
    fake_http(httpx.ConnectError('refused'))
    got = asyncio.run(http_proxy_anonymity('http://h:8080', direct_ip='198.51.100.7'))
    assert not got['ok'] and got['anonymity'] == '' and 'не достучаться' in got['error']


def test_anonymity_asks_direct_ip_when_not_passed(fake_http, monkeypatch):
    async def fake_direct(force=False):
        return {'ok': True, 'ip': '198.51.100.7', 'country': '', 'ms': 0, 'error': ''}

    monkeypatch.setattr(mod, 'http_proxy_direct_ip', fake_direct)
    fake_http(_Resp(payload={'origin': '203.0.113.5', 'headers': {}}))
    assert asyncio.run(http_proxy_anonymity('http://h:8080'))['anonymity'] == 'elite'


# ————— страна выхода: батчи ip-api —————

def test_country_maps_query_dedupes_skips_failures(fake_http):
    fake_http(_Resp(payload=[
        {'query': '1.1.1.1', 'countryCode': 'de', 'status': 'success', 'isp': 'X'},
        {'query': '1.1.1.1', 'countryCode': 'DE', 'status': 'success', 'isp': 'X'},   # дубль
        {'query': '2.2.2.2', 'countryCode': 'fr', 'status': 'fail'},                  # сбойный ряд
    ]))
    got = asyncio.run(http_proxy_country(['1.1.1.1:3128', '1.1.1.1', '2.2.2.2']))
    assert got == {'1.1.1.1': {'country': 'DE', 'isp': 'X'}}
    posts = [c for c in _Client.calls if c[0] == 'post']
    assert posts[0][2] == [{'query': '1.1.1.1'}, {'query': '2.2.2.2'}]   # порт отрезан, дедуп


def test_country_batches_and_naps_between(fake_http, monkeypatch):
    fake_http(*[_Resp(payload=[])] * 2)
    monkeypatch.setattr(mod, 'HTTP_PROXY_COUNTRY_NAP', 0)      # живую паузу в 4.2 с не ждём
    ips = [f'10.0.{i // 100}.{i % 100}' for i in range(150)]
    asyncio.run(http_proxy_country(ips))
    assert [len(c[2]) for c in _Client.calls if c[0] == 'post'] == [100, 50]


def test_country_empty_input_makes_no_traffic(fake_http):
    fake_http()                                        # сеть под замком — и так тихо
    assert asyncio.run(http_proxy_country([])) == {}
    assert _Client.calls == []


def test_country_silent_service_is_empty_dict(fake_http):
    fake_http(httpx.ConnectError('service down'))
    assert asyncio.run(http_proxy_country(['1.1.1.1'])) == {}
