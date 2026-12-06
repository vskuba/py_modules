"""Тесты `web_peek`: разбор ответа и маркеры — клиент пула подменён, сети нет.

Проверяется то, что не видно из `httpx` само: форма ответа, `json`/`None`,
номера строк маркеров и доводка адреса выхода без схемы.
"""
import asyncio

import pytest

import web_.web_peek as peek_mod
from web_.web_peek import _proxy_url, web_peek, web_peek_markers


class _Resp:
    """Подмена ответа httpx: тело байтами, `json()` бросает ValueError как настоящий."""

    def __init__(self, status=200, body=b'hello', headers=None, url='https://site.test/x'):
        self.status_code, self.content, self.url = status, body, url
        self.headers = headers or {'server': 'nginx'}

    @property
    def text(self):
        return self.content.decode('utf-8')

    def json(self):
        import json
        return json.loads(self.content)


class _Client:
    """Подмена `http_pool_client`: вместо сети — записанные доводы запроса."""

    def __init__(self, sink, resp):
        self.sink, self.resp = sink, resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, content=None, headers=None):
        self.sink.update({'method': method, 'url': url, 'content': content,
                          'headers': headers})
        return self.resp


def _pool(monkeypatch, sink, resp):
    """Клиент-подделка + запись того, как его собрали (таймаут, proxy, redirects)."""
    def factory(**kw):
        sink.update({'factory': kw})
        return _Client(sink, resp)
    monkeypatch.setattr(peek_mod, 'http_pool_client', factory)
    return sink


# ————— форма ответа —————

def test_answer_shape_is_named_in_full(monkeypatch):
    """Статус, заголовки, длина в байтах, текст и конечный адрес — одним словарём."""
    sink = _pool(monkeypatch, {}, _Resp(status=201, body='привет'.encode(),
                                        url='https://site.test/final'))
    out = asyncio.run(web_peek('https://site.test/x'))
    assert out['status'] == 201
    assert out['headers']['server'] == 'nginx'
    assert out['length'] == len('привет'.encode())          # байты, а не символы
    assert out['text'] == 'привет' and out['json'] is None
    assert out['url'] == 'https://site.test/final'
    assert sink['method'] == 'GET' and sink['content'] is None


def test_json_body_is_parsed_and_html_is_not(monkeypatch):
    """JSON разбирается в объект; не-JSON — None, а не исключение."""
    monkeypatch.setattr(peek_mod, 'http_pool_client',
                        lambda **kw: _Client({}, _Resp(body=b'{"a": 1}')))
    assert asyncio.run(web_peek('https://site.test/api'))['json'] == {'a': 1}

    monkeypatch.setattr(peek_mod, 'http_pool_client',
                        lambda **kw: _Client({}, _Resp(body=b'<html>nope')))
    assert asyncio.run(web_peek('https://site.test/'))['json'] is None


def test_request_arguments_reach_the_client(monkeypatch):
    """Метод, тело и заголовки уходят запросу как есть; собранному клиенту — redirect и таймаут."""
    sink = _pool(monkeypatch, {}, _Resp())
    asyncio.run(web_peek('https://site.test/x', method='POST', content='{"a":1}',
                         headers={'X-Test': '1'}, timeout=7, follow_redirects=True))
    assert sink['method'] == 'POST' and sink['content'] == '{"a":1}'
    assert sink['headers'] == {'X-Test': '1'}
    assert sink['factory']['follow_redirects'] is True and sink['factory']['timeout'] == 7


def test_proxy_without_scheme_gets_http_prefix(monkeypatch):
    """`ip:port` реестров прокси httpx не понятен — доводим до `http://...`; схему не трогаем."""
    sink = _pool(monkeypatch, {}, _Resp())
    asyncio.run(web_peek('https://site.test/x', proxy='203.0.113.7:3128'))
    assert sink['factory']['proxy'] == 'http://203.0.113.7:3128'
    asyncio.run(web_peek('https://site.test/x', proxy='socks5://h:1080'))
    assert sink['factory']['proxy'] == 'socks5://h:1080'
    asyncio.run(web_peek('https://site.test/x'))            # выхода нет — пусто, не None
    assert sink['factory']['proxy'] == ''


@pytest.mark.parametrize('given, want', [
    ('h:8080', 'http://h:8080'),                      # реестр прокси без схемы
    (' h:8080 ', 'http://h:8080'),                    # пробелы из буфера обмена
    ('user:pw@h:3128', 'http://user:pw@h:3128'),      # логин без схемы — тоже доводим
    ('https://h:8443', 'https://h:8443'),             # схема есть — не трогаем
])
def test_proxy_url_normalization(given, want):
    assert _proxy_url(given) == want


# ————— маркеры —————

def test_markers_name_line_numbers(monkeypatch):
    """Grep-поведение: номер строки первого вхождения, отсутствующий — None, статус рядом."""
    async def fake_peek(url, **kw):
        return {'status': 200, 'text': 'шапка\n<div id="root">\nкаркас\nкаркас тоже'}
    monkeypatch.setattr(peek_mod, 'web_peek', fake_peek)

    out = asyncio.run(web_peek_markers('https://site.test/',
                                       ['<div id="root">', 'нет такого', 'каркас']))
    assert out == {'status': 200, '<div id="root">': 2, 'нет такого': None, 'каркас': 3}
