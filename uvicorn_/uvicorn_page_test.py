"""Тесты `uvicorn_page`: переписка корневых ссылок и поиск маркера в раздаче — офлайн.

Панель подставлена фикстурами `_page_client`/`_text_client`: проверяется ровно то,
ради чего модуль написан, — что `href/src/action="/..."` и `url(/...)` переписаны
на адрес панели (а относительные и чужие адреса — нет), что имя файла берётся
из path, и что `serves` называет номер строки выдачи.
"""
import asyncio
import httpx
import pytest

import uvicorn_.uvicorn_page as page_mod
from uvicorn_.uvicorn_page import uvicorn_page_capture, uvicorn_page_serves

ORIGIN = 'http://127.0.0.1:8011'


class _Resp:
    def __init__(self, text='', status_code=200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(f'{self.status_code}', request=None, response=None)


class _Client:
    def __init__(self, resp):
        self.base_url = ORIGIN + '/'
        self.resp = resp
        self.closed = False
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw))
        return self.resp

    async def aclose(self):
        self.closed = True


def _client_for(monkeypatch, resp):
    made = []
    async def fake_client(base=''):
        client = _Client(resp)
        made.append(client)
        return client
    monkeypatch.setattr(page_mod, 'uvicorn_panel_client', fake_client)
    return made


# ————— capture: переписка ссылок —————

def test_uvicorn_page_capture_rewrites_root_links(tmp_path, monkeypatch):
    """Корневые href/src/action/url резолвятся на панель: иначе прогон теряет ассеты."""
    html = ('<link href="/static/css/a.css"><img src="/img/b.png">'
            '<form action="/post"><style>.x{background:url(/img/bg.png)}</style>')
    _client_for(monkeypatch, _Resp(html))
    out = str(tmp_path / 'page.html')
    got = asyncio.run(uvicorn_page_capture('/admin/p', out=out))
    body = open(got, encoding='utf-8').read()
    assert f'href="{ORIGIN}/static/css/a.css"' in body
    assert f'src="{ORIGIN}/img/b.png"' in body
    assert f'action="{ORIGIN}/post"' in body
    assert f'url({ORIGIN}/img/bg.png)' in body
    assert '="/' not in body and 'url(/' not in body       # корневых ссылок не осталось


def test_uvicorn_page_capture_keeps_foreign_and_relative_links(tmp_path, monkeypatch):
    """Чужие (http…), относительные и фрагментные ссылки не переписываются: они и так живы."""
    html = ('<a href="https://cdn.example/x.js">a</a>'
            '<a href="rel/z.css">c</a><a href="#top">d</a>'
            '<style>.y{background:url("img/tile.png")}</style>')
    _client_for(monkeypatch, _Resp(html))
    out = str(tmp_path / 'p.html')
    body = open(asyncio.run(uvicorn_page_capture('/p', out=out)), encoding='utf-8').read()
    for keep in ('href="https://cdn.example/x.js"',
                 'href="rel/z.css"', 'href="#top"', 'url("img/tile.png")'):
        assert keep in body


@pytest.mark.xfail(strict=True,
                   reason='BUG: `href="//cdn.example/x.js"` — не корневая ссылка (чужой хост), '
                          'но регулярка принимает и её: на выходе `origin//cdn.example` — '
                          'ресурс уезжает на панель и отсутствует')
def test_uvicorn_page_capture_keeps_protocol_relative_links(tmp_path, monkeypatch):
    """`//host/path` браузер читает как чужой хост — переписывать её на панель нельзя."""
    html = '<script src="//cdn.example/y.js"></script>'
    _client_for(monkeypatch, _Resp(html))
    out = str(tmp_path / 'p.html')
    body = open(asyncio.run(uvicorn_page_capture('/p', out=out)), encoding='utf-8').read()
    assert body == html


def test_uvicorn_page_capture_rewrites_quoted_css_url(tmp_path, monkeypatch):
    """`url("/x")` в кавычках — та же корневая ссылка: кавычка сохраняется, путь — на панели."""
    html = '.a{background:url("/i/one.png")}.b{background:url(\'/i/two.png\')}'
    _client_for(monkeypatch, _Resp(html))
    out = str(tmp_path / 'p.html')
    body = open(asyncio.run(uvicorn_page_capture('/p', out=out)), encoding='utf-8').read()
    assert f'url("{ORIGIN}/i/one.png")' in body
    assert f"url('{ORIGIN}/i/two.png')" in body


def test_uvicorn_page_capture_posts_json_body(tmp_path, monkeypatch):
    """dict-тело доезжает как JSON, строка — нет: страница сама решает формат."""
    made = _client_for(monkeypatch, _Resp('<p>ok</p>'))
    asyncio.run(uvicorn_page_capture('/api/x', out=str(tmp_path / 'o.html'),
                                     method='POST', body={'a': 1}))
    [(method, path, kw)] = made[0].calls
    assert (method, path, kw['json']) == ('POST', '/api/x', {'a': 1})
    made = _client_for(monkeypatch, _Resp('<p>ok</p>'))
    asyncio.run(uvicorn_page_capture('/api/x', out=str(tmp_path / 'o.html'), body='сырой текст'))
    assert made[0].calls[0][2]['json'] is None


def test_uvicorn_page_capture_default_name_from_path(tmp_path, monkeypatch):
    """Файл без `out`: имя — из последнего куска path, у корня — index, `?` отброшен."""
    _client_for(monkeypatch, _Resp('<p>ok</p>'))
    monkeypatch.setattr(page_mod.tempfile, 'mkdtemp', lambda prefix='': str(tmp_path))
    assert asyncio.run(uvicorn_page_capture('/admin/photo/girls')).endswith('/girls.html')
    assert asyncio.run(uvicorn_page_capture('/')).endswith('/index.html')
    assert asyncio.run(uvicorn_page_capture('/page?tab=2')).endswith('/page.html')


def test_uvicorn_page_capture_propagates_http_error(tmp_path, monkeypatch):
    """Панель ответила 500 —capture бросает, а не пишет файл ошибки как страницу."""
    _client_for(monkeypatch, _Resp('<h1>Internal</h1>', 500))
    out = tmp_path / 'never.html'
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(uvicorn_page_capture('/broken', out=str(out)))
    assert not out.exists()


def test_uvicorn_page_capture_closes_client(tmp_path, monkeypatch):
    """Клиент закрывается в любом случае: пул соединений не течёт на каждом capture."""
    made = _client_for(monkeypatch, _Resp('<p>ok</p>'))
    asyncio.run(uvicorn_page_capture('/p', out=str(tmp_path / 'p.html')))
    assert made[0].closed


# ————— serves: маркер в раздаче —————

def test_uvicorn_page_serves_names_line_of_marker(monkeypatch):
    """Правка доехала — назван номер строки и сама строка, а не просто «да»."""
    text = '<html>\n<div class="a">\n<div class="new-grid">\n</html>'
    _client_for(monkeypatch, _Resp(text))
    got = asyncio.run(uvicorn_page_serves('new-grid', '/admin/p'))
    assert got == {'found': True, 'path': '/admin/p', 'line': 3,
                   'text': '<div class="new-grid">'}


def test_uvicorn_page_serves_reports_absence(monkeypatch):
    """Маркера нет — найден False, строки нет; это «правка не доехала», не ошибка."""
    _client_for(monkeypatch, _Resp('<html>\n<div class="old">\n</html>'))
    got = asyncio.run(uvicorn_page_serves('new-grid', '/admin/p'))
    assert got == {'found': False, 'path': '/admin/p', 'line': None, 'text': ''}


def test_uvicorn_page_serves_truncates_long_line(monkeypatch):
    """Строка среза до 160 знаков: весь HTML минифицированной страницы не влезает в довод."""
    _client_for(monkeypatch, _Resp('<div>' + 'x' * 300 + 'MARK' + 'y' * 300 + '</div>'))
    got = asyncio.run(uvicorn_page_serves('MARK', '/min'))
    assert got['found'] and got['line'] == 1 and len(got['text']) == 160


def test_uvicorn_page_serves_strips_line(monkeypatch):
    """Отступ шаблона в человек-строку не тащится: строка из выдачи срезана по краям."""
    _client_for(monkeypatch, _Resp('   \t  MARK   \n'))
    got = asyncio.run(uvicorn_page_serves('MARK', '/p'))
    assert got['text'] == 'MARK'
