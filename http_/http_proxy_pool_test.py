"""Тесты пула прокси: лист-апи, прогрев до цели, ротация попыток — офлайн."""
import asyncio
import urllib.parse

import httpx
import pytest

import http_.http_proxy_pool as pool
from http_.http_proxy_pool import (http_proxy_pool_alive, http_proxy_pool_country_sources,
                                   http_proxy_pool_fetch, http_proxy_pool_rotate)

# ————— список источников по стране —————

def test_country_sources_fill_both_registers():
    urls = http_proxy_pool_country_sources(' ua ')
    assert len(urls) == len(pool.HTTP_PROXY_POOL_COUNTRY_SOURCES)
    assert 'country=ua&' in urls[0]                 # proxyscrape ждёт строчный код
    assert 'country=UA' in urls[1]                   # geonode — заглавный
    assert '/countries/UA/data.txt' in urls[3]
    assert not any('{' in u for u in urls)           # подстановок не осталось


def test_country_sources_empty_country_leaves_nothing_but_placeholders_gone():
    urls = http_proxy_pool_country_sources('')
    assert not any('{' in u for u in urls)           # пустой код — пустая подстановка, не `{upper}`


# ————— фальшивые ответы лист-апи —————

class _Resp:
    def __init__(self, payload=None, text='', status_code=200):
        self._payload, self.text, self.status_code = payload, text, status_code

    def json(self):
        if self._payload is None:
            raise ValueError('не JSON')
        return self._payload


class _Client:
    """Один клиент на fetch; ответ выбирается по URL — как на настоящем стенде."""

    _by_url = {}

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        reply = _Client._by_url[urlsplit(url)]
        if isinstance(reply, Exception):
            raise reply
        return reply


def urlsplit(url):
    return urllib.parse.urlsplit(url).netloc


@pytest.fixture
def fake_sources(monkeypatch):
    def start(**by_host):
        _Client._by_url = by_host
        monkeypatch.setattr(pool.httpx, 'AsyncClient', _Client)
    return start


# ————— сборка списка из лист-апи —————

def test_fetch_reads_geonode_json(fake_sources):
    fake_sources(**{'api.geonode.test': _Resp(payload={
        'data': [{'ip': '1.1.1.1', 'port': '8080'}, {'ip': '2.2.2.2', 'port': 3128}]})})
    got = asyncio.run(http_proxy_pool_fetch(('https://api.geonode.test/list',), limit=0))
    assert got['ok'] and got['count'] == 2 and got['proxies'] == ['1.1.1.1:8080', '2.2.2.2:3128']
    assert got['errors'] == []


def test_fetch_reads_openproxylist_hydra(fake_sources):
    fake_sources(**{'api.openproxylist.test': _Resp(payload={
        'hydra:member': [{'ip': '3.3.3.3', 'port': '80'}]})})
    got = asyncio.run(http_proxy_pool_fetch(('https://api.openproxylist.test/v2',), limit=0))
    assert got['proxies'] == ['3.3.3.3:80']


def test_fetch_reads_plain_text_list_including_comment_lines(fake_sources):
    """Текстовые листы: `ip:port`, `ip:port:страна` и шапки-комменты — regex ловит все."""
    fake_sources(**{'raw.githubusercontent.test': _Resp(text='# update 2026\n1.2.3.4:8080\n'
                                                         '5.6.7.8:3128:DE\n')})
    got = asyncio.run(http_proxy_pool_fetch(('https://raw.githubusercontent.test/l/http.txt',),
                                            limit=0))
    assert got['proxies'] == ['1.2.3.4:8080', '5.6.7.8:3128']


def test_fetch_dedupes_across_sources(fake_sources):
    fake_sources(**{'a.test': _Resp(text='1.1.1.1:8080\n'),
                    'b.test': _Resp(text='1.1.1.1:8080\n2.2.2.2:80\n')})
    got = asyncio.run(http_proxy_pool_fetch(('https://a.test/l', 'https://b.test/l'), limit=0))
    assert got['proxies'] == ['1.1.1.1:8080', '2.2.2.2:80'] and got['count'] == 2


def test_fetch_dead_source_lands_in_errors_by_host(fake_sources):
    fake_sources(**{'dead.test': httpx.ConnectError('no route'),
                    'live.test': _Resp(text='1.1.1.1:8080')})
    got = asyncio.run(http_proxy_pool_fetch(('https://dead.test/list', 'https://live.test/l'),
                                            limit=0))
    assert got['ok'] and got['errors'] == ['dead.test']          # кто молчит — по хосту видно


def test_fetch_empty_json_list_counts_as_error(fake_sources):
    fake_sources(**{'a.test': _Resp(payload={'data': []})})
    got = asyncio.run(http_proxy_pool_fetch(('https://a.test/list',), limit=0))
    assert not got['ok'] and got['errors'] == ['a.test']


def test_fetch_limit_slices_after_count(fake_sources):
    fake_sources(**{'a.test': _Resp(text='1.1.1.1:80\n2.2.2.2:80\n')})
    got = asyncio.run(http_proxy_pool_fetch(('https://a.test/l',), limit=1))
    assert got['count'] == 2 and got['proxies'] == ['1.1.1.1:80']   # «сколько было» ≠ «сколько отдали»


# ————— прогрев до конкретной цели —————

class _ProbeClient:
    """Клиент прогревки: на `proxy=` отвечает заранее заведенная судьба адреса."""

    _by_proxy = {}

    def __init__(self, proxy=None, **kwargs):
        self._proxy = proxy

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        reply = _ProbeClient._by_proxy[self._proxy]
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def fake_probes(monkeypatch):
    def start(**by_proxy):
        _ProbeClient._by_proxy = by_proxy
        monkeypatch.setattr(pool.httpx, 'AsyncClient', _ProbeClient)
    return start


def test_alive_keeps_only_200_with_real_page(fake_probes):
    fake_probes(**{'http://1.1.1.1:80': _Resp(text='x' * 1001),        # живая страница
                   'http://2.2.2.2:80': _Resp(text='x' * 50)})         # 200, но заглушка
    got = asyncio.run(http_proxy_pool_alive(['1.1.1.1:80', '2.2.2.2:80'], 'https://site.test'))
    assert got['alive'] == ['1.1.1.1:80']
    assert got['checked'] == 2


def test_alive_reports_code_and_length_for_empty_answer(fake_probes):
    fake_probes(**{'http://2.2.2.2:80': _Resp(text='x' * 50)})
    got = asyncio.run(http_proxy_pool_alive(['2.2.2.2:80'], 'https://site.test'))
    assert got['dead'][0]['error'] == 'http=200 len=50'


def test_alive_reports_exception_type(fake_probes):
    fake_probes(**{'http://9.9.9.9:8080': httpx.ConnectError('refused')})
    got = asyncio.run(http_proxy_pool_alive(['9.9.9.9:8080'], 'https://site.test'))
    assert got['dead'][0]['error'] == 'ConnectError'


def test_alive_empty_list_is_clean_run(fake_probes):
    assert asyncio.run(http_proxy_pool_alive([], 'https://site.test')) == \
        {'alive': [], 'dead': [], 'checked': 0}


@pytest.mark.xfail(strict=True, reason='BUG: в dead тонет адрес прокси — в первую позицию '
                                       'кортежа одна() возвращает None вместо p, поэтому '
                                       "'dead' приходит с proxy=None (http_proxy_pool_alive)")
def test_alive_dead_entry_names_its_proxy(fake_probes):
    """Словарь dead обещает адрес (`{'proxy':…, 'error':…}`), иначе прогретый список
    нельзя подчистить — непонятно, какой адрес выбросить."""
    fake_probes(**{'http://9.9.9.9:8080': httpx.ConnectError('refused')})
    got = asyncio.run(http_proxy_pool_alive(['9.9.9.9:8080'], 'https://site.test'))
    assert got['dead'][0]['proxy'] == '9.9.9.9:8080'


# ————— ротация попыток —————

def test_rotate_normalizes_plain_addresses():
    r = http_proxy_pool_rotate(['1.2.3.4:8080'])
    assert r['next']() == 'http://1.2.3.4:8080'          # вызывающий ждёт полный url для http_pool


def test_rotate_keeps_full_urls_as_is():
    assert http_proxy_pool_rotate(['socks5://h:1080'])['next']() == 'socks5://h:1080'


def test_rotate_gives_per_ip_deals_each_then_wraps():
    r = http_proxy_pool_rotate(['1.1.1.1:80', '2.2.2.2:80'], per_ip=2)
    got = [r['next']() for _ in range(4)]
    assert got == ['http://1.1.1.1:80', 'http://1.1.1.1:80',
                   'http://2.2.2.2:80', 'http://2.2.2.2:80']   # по кругу, по два раздачи
    assert r['next']() == ''                                   # запас кончился — пустая строка


def test_rotate_burn_removes_proxy_from_rotation():
    r = http_proxy_pool_rotate(['1.1.1.1:80', '2.2.2.2:80'])
    first = r['next']()
    r['burn'](first)
    assert r['next']() == 'http://2.2.2.2:80'            # сгоревший больше не выдаётся


def test_rotate_left_counts_remaining_deals():
    r = http_proxy_pool_rotate(['1.1.1.1:80', '2.2.2.2:80'], per_ip=2)
    assert r['left']() == 4
    r['next']()
    assert r['left']() == 3
    r['burn']('http://2.2.2.2:80')
    assert r['left']() == 1


def test_rotate_empty_pool_always_answers_empty():
    assert http_proxy_pool_rotate([])['next']() == ''
