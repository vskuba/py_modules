"""Тесты `uvicorn_mirror`: копия страницы как исток — офлайн, локальным портом.

Панель подставлена намертво (`_body_and_origin`/`uvicorn_panel_client`), наружу
тест не ходит вовсе: зеркало слушает 127.0.0.1 на эфемерном порту, и запросы к
нему — разговор процесса с самим собой. Проверяются обёртка JS-зонда, ожидание
корутины из синхронного и из асинхронного кода, отдача тела копии по её пути и
прокси со всеми методами — вместе с `content-type` (без него панель отвечает
422 на исправную ручку).
"""
import asyncio
import contextlib
import urllib.error
import urllib.request

import httpx
import pytest

import uvicorn_.uvicorn_mirror as mirror
import uvicorn_.uvicorn_panel as panel_mod
from uvicorn_.uvicorn_mirror import uvicorn_mirror

HTML = '<html>КОПИЯ</html>'


# ————— обёртка JS-зонда —————

def test_uvicorn_mirror_script_delays_and_closes_promise():
    """Тело без `return` обязано закрыть промис: без сентинела `done` не наступит."""
    script = mirror._script('document.title', 1500)
    assert script.startswith('await new Promise(r => setTimeout(r, 1500));')
    assert script.rstrip().endswith('return 1;')


def test_uvicorn_mirror_script_keeps_own_return():
    """Тело с `return`/`done(` — без досланного сентинела: у зонда свой итог."""
    assert mirror._script('return document.querySelectorAll("a").length', 0) \
        == 'return document.querySelectorAll("a").length'
    assert 'return 1' not in mirror._script('done(42)', 0)


def test_uvicorn_mirror_script_empty_body_still_resolves():
    """Пустое тело — голый промис, обязанный разрезовиться: сентинел дослан."""
    assert 'return 1;' in mirror._script('', 0)


def test_uvicorn_mirror_script_without_settle_has_no_delay():
    """`settle=0` — ни слова про setTimeout: зонду нечего выжидать."""
    assert 'setTimeout' not in mirror._script('return 2', 0)


# ————— ожидание корутины —————

def test_uvicorn_mirror_run_sync_from_plain_code():
    """Из синхронного кода — голый asyncio.run, результат на месте."""
    async def work():
        return 42
    assert mirror._run_sync(work()) == 42


def test_uvicorn_mirror_run_sync_inside_running_loop():
    """Из живого цикла голый asyncio.run падает «cannot be called from a running
    loop» — корутина уезжает в свой поток, результат возвращается здесь."""
    async def work():
        await asyncio.sleep(0)
        return 7
    async def caller():
        return mirror._run_sync(work())
    assert asyncio.run(caller()) == 7


def test_uvicorn_mirror_run_sync_reraises_in_loop():
    """Отказ корутины приходит отказом вызывающему, а не гаснет в потоке."""
    async def work():
        raise ValueError('внутри плохо')
    async def caller():
        return mirror._run_sync(work())
    with pytest.raises(ValueError):
        asyncio.run(caller())


# ————— копия страницы —————

class _PanelClient:
    def __init__(self, body=HTML):
        self.base_url = 'http://127.0.0.1:8011/'
        self.cookies = httpx.Cookies()
        self.body = body
        self.calls = []
        self.closed = False

    async def request(self, method, path):
        self.calls.append((method, path))
        return type('_R', (), {'text': self.body})()

    async def aclose(self):
        self.closed = True


def _panel(monkeypatch, body=HTML):
    """Вход в панель подставлен: адрес-исток и тело копии — без сети."""
    made = []
    async def fake_client(base='', user='', password=''):
        client = _PanelClient(body)
        made.append((client, base, user, password))
        return client
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_client', fake_client)
    return made


def test_uvicorn_mirror_body_and_origin_fetches_page_fresh(monkeypatch):
    """Копия снимается одним заходом: страница (с запросом!), origin без слэша, кука."""
    made = _panel(monkeypatch)
    body, origin, cookies = asyncio.run(
        mirror._body_and_origin('/admin/x?tab=2', 'http://ignored:1'))
    assert body == HTML and origin == 'http://127.0.0.1:8011'
    client = made[0][0]
    assert client.calls == [('GET', '/admin/x?tab=2')] and client.closed


class _Api:
    """Подмена httpx.Client, которым зеркало проксирует на панель."""

    def __init__(self, **kw):
        self.init = kw
        self.calls = []
        self.closed = False

    def request(self, method, path, content=None, headers=None):
        self.calls.append((method, path, content, headers))
        if '/dead' in path:
            raise httpx.ConnectError('панель мертва')
        return type('_R', (), {'status_code': 201, 'content': b'{"ok": 1}',
                               'headers': {'content-type': 'application/json'}})()

    def close(self):
        self.closed = True


def _copy(monkeypatch, apis, body=HTML, origin='http://127.0.0.1:1'):
    """Зеркало над копией: панель-исток недостижима, прокси — подмена."""
    async def fake_body(page, base, user='', password=''):
        return body, origin, httpx.Cookies()
    monkeypatch.setattr(mirror, '_body_and_origin', fake_body)

    def factory(**kw):
        api = _Api(**kw)
        apis.append(api)
        return api
    monkeypatch.setattr(mirror.httpx, 'Client', factory)


def _origin_of(url):
    return 'http://127.0.0.1:' + url.split('/')[2].split(':')[1]


def test_uvicorn_mirror_serves_copy_at_its_own_path(monkeypatch):
    """Тело копии отдаётся по её пути (запрос — не помеха), адрес — с запросом."""
    _copy(monkeypatch, [])
    with uvicorn_mirror('/admin/x?tab=2') as url:
        assert url.startswith('http://127.0.0.1:')
        assert url.endswith('/admin/x?tab=2')
        with urllib.request.urlopen(url, timeout=5) as r:
            assert r.read().decode('utf-8') == HTML
            assert r.headers['content-type'].startswith('text/html')
        other = _origin_of(url) + '/admin/x?tab=9'
        with urllib.request.urlopen(other, timeout=5) as r:
            assert r.read().decode('utf-8') == HTML       # запрос к пути копии не относится


def test_uvicorn_mirror_proxies_the_rest_with_content_type(monkeypatch):
    """Всё остальное — на панель любым методом; POST везёт content-type:
    без него панель не берётся разбирать JSON и отвечает 422 на исправную ручку."""
    apis = []
    _copy(monkeypatch, apis)
    with uvicorn_mirror('/p') as url:
        root = _origin_of(url)
        with urllib.request.urlopen(root + '/static/a.js', timeout=5) as r:
            assert (r.status, r.read()) == (201, b'{"ok": 1}')
            assert r.headers['content-type'] == 'application/json'
        req = urllib.request.Request(root + '/api/save', data=b'{"a":1}',
                                     headers={'content-type': 'application/json'})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 201
    (api,) = apis
    assert api.init['base_url'] == 'http://127.0.0.1:1'    # прокси бьёт в origin копии
    assert api.calls[0] == ('GET', '/static/a.js', None, None)
    method, path, content, headers = api.calls[1]
    assert (method, path, content) == ('POST', '/api/save', b'{"a":1}')
    assert headers == {'content-type': 'application/json'}


@pytest.mark.xfail(strict=True,
                   reason='BUG: текст статуса в `send_error(502, …)` кириллический, а заголовок '
                          'ответа кодируется в latin-1 — UnicodeEncodeError в нити обработчика, '
                          'клиент получает разрыв соединения вместо 502')
def test_uvicorn_mirror_dead_panel_answers_502(monkeypatch):
    """Панель умерла между снятием копии и запросом — 502, а не разрыв соединения."""
    apis = []
    _copy(monkeypatch, apis)
    code = None
    with uvicorn_mirror('/p') as url:
        try:
            urllib.request.urlopen(_origin_of(url) + '/api/dead', timeout=5)
        except urllib.error.HTTPError as e:
            code = e.code
    assert code == 502


def test_uvicorn_mirror_closes_proxy_on_exit(monkeypatch):
    """Выход из зеркала закрывает вошедший клиент: соединения не текут."""
    apis = []
    _copy(monkeypatch, apis)
    with uvicorn_mirror('/p') as url:
        urllib.request.urlopen(_origin_of(url) + '/static/a.js', timeout=5)
    assert apis[0].closed
