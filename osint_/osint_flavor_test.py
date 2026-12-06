"""Тесты `osint_flavor` — офлайн: класс по вкусу ответа на подставном httpx.

Проверяется сборка URL и utm-зонда, таблица классов (ghost/congrat/shop/land/
page и пустой 404), разбор сетевых ошибок на nx/dns/down и порядок sweep.
"""
import httpx
import pytest

import osint_.osint_flavor as flavor
from osint_.osint_flavor import osint_flavor_probe, osint_flavor_sweep


# ————— запрос и классы —————

def test_url_built_and_utm_probe_sent(monkeypatch):
    """Голое имя → `http://имя/`; utm-зонд и представление в заголовках."""
    get = _get(_Resp())
    _patch(monkeypatch, get)
    osint_flavor_probe('auebox.shop')
    call = get.calls[0]
    assert call['url'] == 'http://auebox.shop/'
    assert call['params'] == {'utm_source': 'probe', 'utm_medium': 'probe'}
    assert 'User-Agent' in call['headers']

    get2 = _get(_Resp())
    _patch(monkeypatch, get2)
    osint_flavor_probe('https://auebox.shop:8443/', utm=False)
    assert get2.calls[0]['url'] == 'https://auebox.shop:8443/'
    assert get2.calls[0]['params'] is None


def test_class_by_markers(monkeypatch):
    """Каждый маркер класса узнаётся в нижнем регистре тела."""
    for body, cls in (('Domain not configured on this server', 'ghost'),
                      ('Домен не привязан к хостингу', 'ghost'),
                      ('Поздравляем! Сайт создан на конвейере', 'congrat'),
                      ('магазин наOkayCMS, корззина пуста', 'shop'),
                      ('<FORM action="/lead" method="post">', 'land'),
                      ('обычная витрина без примесей', 'page')):
        _patch(monkeypatch, _get(_Resp(body=body)))
        assert osint_flavor_probe('x.shop')['class'] == cls, body


def test_shop_and_land_need_200(monkeypatch):
    """Магазин/лендинг — только на 200; тот же текст на 404 остаётся `page`."""
    _patch(monkeypatch, _get(_Resp(body='корзина OpenCart', status=404)))
    assert osint_flavor_probe('x.shop')['class'] == 'page'


def test_empty_404_is_ghost(monkeypatch):
    """Пустой 404 — заглушка хостера (`ghost`), непустой — `page` (см. выше)."""
    _patch(monkeypatch, _get(_Resp(body='   ', status=404)))
    assert osint_flavor_probe('x.shop')['class'] == 'ghost'


def test_response_fields_recorded(monkeypatch):
    """Код, размер тела, адрес после редиректа и имена utm-кук — в ответе пробы."""
    _patch(monkeypatch, _get(_Resp(body='x' * 7, cookies=('utm_source', 'sid'),
                                   url='http://cdn.auebox.shop/')))
    res = osint_flavor_probe('auebox.shop')
    assert res['ok'] and res['error'] == ''
    assert res['code'] == 200 and res['size'] == 7
    assert res['ip'] == 'http://cdn.auebox.shop/'
    assert res['cookies'] == ['utm_source', 'sid']


# ————— сетевые ошибки —————

def test_dns_nx_goes_to_nx(monkeypatch):
    """NXDOMAIN (`nodename…`) — класс `nx`."""
    _patch(monkeypatch, _get(httpx.ConnectError('[-2] nodename nor servname provided')))
    res = osint_flavor_probe('gone.shop')
    assert not res['ok'] and res['class'] == 'nx' and res['error'] == 'ConnectError'


def test_timeout_is_down(monkeypatch):
    """Таймаут — `down`."""
    _patch(monkeypatch, _get(httpx.ReadTimeout('timed out')))
    assert osint_flavor_probe('x.shop')['class'] == 'down'


@pytest.mark.xfail(strict=True,
                   reason='BUG: TCP "connection refused" is classified as "dns" '
                          '(`connect` and `refused` in the error text), but a closed '
                          'port is not a DNS problem — the module docstring itself says '
                          'a port closed yesterday should look like "down"')
def test_refused_port_is_down_not_dns(monkeypatch):
    """Порт закрыт (`connection refused`) — это `down`, а не DNS-проблема."""
    _patch(monkeypatch, _get(httpx.ConnectError('[Errno 111] Connection refused')))
    res = osint_flavor_probe('x.shop')
    assert not res['ok'] and res['class'] == 'down'


# ————— пачка —————

def test_sweep_keeps_order_and_wraps_string(monkeypatch):
    """Sweep: порядок как в names, строка — как один элемент."""
    seen = []

    def fake_probe(name, *, utm, timeout):
        seen.append(name)
        return {'name': name, 'code': 0}

    monkeypatch.setattr(flavor, 'osint_flavor_probe', fake_probe)
    assert [r['name'] for r in osint_flavor_sweep(['b.shop', 'a.shop'])] == ['b.shop', 'a.shop']
    assert [r['name'] for r in osint_flavor_sweep('solo.shop')] == ['solo.shop']


# ————— подставные —————


class _Resp:
    class _Ck:
        def __init__(self, name):
            self.name = name

    def __init__(self, body='pure page', status=200, cookies=(), url='http://x/'):
        self.text, self.status_code, self.url = body, status, url
        self.cookies = [_Resp._Ck(c) for c in cookies]


def _get(*replies):
    calls, seq = [], list(replies)

    def fake(url, params=None, timeout=None, follow_redirects=False,
             headers=None, **_):
        calls.append({'url': url, 'params': params, 'headers': headers or {}})
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    fake.calls = calls
    return fake


def _patch(monkeypatch, get):
    monkeypatch.setattr(flavor.httpx, 'get', get)
