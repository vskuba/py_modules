"""Тесты `uvicorn_panel`: адрес из compose, вход JSON-ом и автоперелогин на 401 — офлайн.

Docker и панель подставлены: проверяется разбор `compose ps --format json`
(состояния, порты, публикация), приоритет явного `BASE_URL` и его игнор при `root`,
формат входа (JSON, не форма), текст отказа (имя есть — пароля нет) и то, что
протухшая кука чинится самим клиентом, а не вызывающим.
"""
import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import project_.project_ as project_mod
import uvicorn_.uvicorn_panel as panel_mod
from uvicorn_.uvicorn_panel import UvicornPanelClient, uvicorn_panel_base, uvicorn_panel_login


def _compose_rows(*rows):
    return '\n'.join(json.dumps(r) for r in rows)


def _fake_compose(monkeypatch, stdout, cwd_seen=None):
    def fake_run(cmd, **kw):
        if cwd_seen is not None:
            cwd_seen.append(kw.get('cwd'))
        return subprocess.CompletedProcess(cmd, 0, stdout, '')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(project_mod, 'project_main_root', lambda root='': Path('/main'))


# ————— адрес панели —————

def test_uvicorn_panel_base_prefers_explicit_url(monkeypatch):
    """BASE_URL задан — его и отдаём, в compose не ходим; хвостовой слэш срезан."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: 'http://panel.example/' if key == 'BASE_URL' else '')
    def boom(*a, **kw):
        raise AssertionError('к compose обращаться нельзя')
    monkeypatch.setattr(subprocess, 'run', boom)
    assert asyncio.run(uvicorn_panel_base()) == 'http://panel.example'


def test_uvicorn_panel_base_takes_published_port(monkeypatch):
    """Без BASE_URL — первый опубликованный порт поднятого uvicorn-сервиса."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: '')
    rows = _compose_rows({'Service': 'app-uvicorn-1', 'State': 'running',
                          'Publishers': [{'PublishedPort': 8011, 'TargetPort': 80}]})
    _fake_compose(monkeypatch, rows)
    assert asyncio.run(uvicorn_panel_base()) == 'http://127.0.0.1:8011'


def test_uvicorn_panel_base_skips_stopped_and_zero_ports(monkeypatch):
    """Умерший сервис и незакрытый порт 0 — не адрес: берём живой с настоящим портом."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: '')
    rows = _compose_rows(
        {'Service': 'old-uvicorn-1', 'State': 'exited', 'Publishers': [{'PublishedPort': 8010}]},
        {'Service': 'app-uvicorn-1', 'State': 'running',
         'Publishers': [{'PublishedPort': 0}, {'PublishedPort': 8012}]})
    _fake_compose(monkeypatch, rows)
    assert asyncio.run(uvicorn_panel_base()) == 'http://127.0.0.1:8012'


def test_uvicorn_panel_base_ignores_non_uvicorn_by_default(monkeypatch):
    """Без довода ищется uvicorn-сервис: соседний nginx с портом — не панель."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: '')
    rows = _compose_rows(
        {'Service': 'nginx-1', 'State': 'running', 'Publishers': [{'PublishedPort': 80}]},
        {'Service': 'app-uvicorn-1', 'State': 'running', 'Publishers': [{'PublishedPort': 8011}]})
    _fake_compose(monkeypatch, rows)
    assert asyncio.run(uvicorn_panel_base()) == 'http://127.0.0.1:8011'


def test_uvicorn_panel_base_filters_by_service_and_port(monkeypatch):
    """Доводы service/port сужают выбор; несовпадение порта — пропуск публикации."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: '')
    rows = _compose_rows(
        {'Service': 'app-uvicorn-1', 'State': 'running',
         'Publishers': [{'PublishedPort': 8011}, {'PublishedPort': 8099}]})
    _fake_compose(monkeypatch, rows)
    assert asyncio.run(uvicorn_panel_base(port='8099')) == 'http://127.0.0.1:8099'


def test_uvicorn_panel_base_raises_when_nothing_published(monkeypatch):
    """Ни одного поднятого сервиса с портом — ValueError с подсказкой про контейнер."""
    monkeypatch.setattr(panel_mod, 'config_setting', lambda key, *a: '')
    _fake_compose(monkeypatch, _compose_rows({'Service': 'x-uvicorn-1', 'State': 'exited',
                                              'Publishers': []}))
    with pytest.raises(ValueError) as e:
        asyncio.run(uvicorn_panel_base())
    assert 'поднят ли контейнер' in str(e.value)


def test_uvicorn_panel_base_with_root_ignores_own_base_url(monkeypatch):
    """С `root` своё BASE_URL не смотрят: сосед зовётся по порту своей выкладки."""
    seen = []
    def settings(key, *a):
        seen.append(key)
        return 'http://my-own-panel:9000'
    monkeypatch.setattr(panel_mod, 'config_setting', settings)
    rows = _compose_rows({'Service': 'app-uvicorn-1', 'State': 'running',
                          'Publishers': [{'PublishedPort': 8013}]})
    _fake_compose(monkeypatch, rows)
    got = asyncio.run(uvicorn_panel_base(root='/other/checkout'))
    assert got == 'http://127.0.0.1:8013' and seen == []


# ————— вход —————

def _login_client(monkeypatch, status_code=200, text=''):
    sent = []
    cookies = httpx.Cookies()
    cookies.set('session', 'abc')

    class _C:
        async def post(self, url, **kw):
            sent.append((url, kw))
            return SimpleNamespace(status_code=status_code, text=text, cookies=cookies)

    @asynccontextmanager
    async def fake_client(timeout=10, **kw):
        yield _C()

    monkeypatch.setattr(panel_mod, 'http_pool_client', fake_client)
    return sent


def test_uvicorn_panel_login_posts_json_not_form(monkeypatch):
    """Контракт панели — JSON-тело: форма-encode дала бы 422 на верном вводе."""
    sent = _login_client(monkeypatch)
    got = asyncio.run(uvicorn_panel_login('http://p:1', 'admin', 'pw'))
    assert dict(got) == {'session': 'abc'}
    [(url, kw)] = sent
    assert url == 'http://p:1/auth/login'
    assert kw['json'] == {'username': 'admin', 'password': 'pw'}
    assert 'data' not in kw and 'files' not in kw


def test_uvicorn_panel_login_failure_names_user_hides_password(monkeypatch):
    """Отказ отказа: адрес и имя — да, пароль — никогда."""
    _login_client(monkeypatch, status_code=401, text='nope')
    with pytest.raises(RuntimeError) as e:
        asyncio.run(uvicorn_panel_login('http://p:1', 'admin', 'secret-pw'))
    msg = str(e.value)
    assert 'http://p:1' in msg and 'admin' in msg and 'nope' in msg
    assert 'secret-pw' not in msg


# ————— клиент с автоперелогин —————

def test_uvicorn_panel_client_logs_in_with_env_credentials(monkeypatch):
    """Готовый клиент: base срезан, кука с входа, учётка из настроек — на репите."""
    async def fake_base(root=''):
        return 'http://127.0.0.1:8011/'
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_base', fake_base)
    monkeypatch.setattr(panel_mod, 'config_setting',
                        lambda key, default='', root='': {'ADMIN_USERNAME': 'boss',
                                                          'ADMIN_PASSWORD': 'pw'}.get(key, default))
    monkeypatch.setattr(panel_mod, 'http_pool_transport',
                        lambda **kw: httpx.MockTransport(lambda r: httpx.Response(200)))
    logged = []
    async def fake_login(base, user, password):
        logged.append((base, user, password))
        cookies = httpx.Cookies()
        cookies.set('session', 'x')
        return cookies
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_login', fake_login)

    async def go():
        client = await panel_mod.uvicorn_panel_client()
        await client.aclose()
        return client
    client = asyncio.run(go())
    assert logged == [('http://127.0.0.1:8011', 'boss', 'pw')]
    assert client._credentials == ('boss', 'pw')
    assert dict(client.cookies) == {'session': 'x'}


def test_uvicorn_panel_client_relogins_on_401_and_resends(monkeypatch):
    """Кука умерла после рестарта панели: 401 — перезаход и повтор того же запроса."""
    seen = []
    def handler(request):
        seen.append(request.headers.get('cookie', ''))
        if 'session=' not in request.headers.get('cookie', ''):
            return httpx.Response(401)
        return httpx.Response(200, json={'ok': True})

    async def fake_login(base, user, password):
        cookies = httpx.Cookies()
        cookies.set('session', 'fresh')
        return cookies
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_login', fake_login)

    async def go():
        client = UvicornPanelClient(base_url='http://127.0.0.1:9',
                                    transport=httpx.MockTransport(handler))
        client._credentials = ('admin', 'pw')
        try:
            return await client.get('/admin/list'), seen
        finally:
            await client.aclose()
    (r, seen) = asyncio.run(go())
    assert r.status_code == 200
    assert len(seen) == 2 and seen[0] == '' and 'session=fresh' in seen[1]


def test_uvicorn_panel_client_without_credentials_returns_401(monkeypatch):
    """Учётки нет — перелогина нет: 401 отдаётся как есть, не прячется."""
    calls = []
    async def fake_login(*a):
        calls.append(a)
        return httpx.Cookies()
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_login', fake_login)

    async def go():
        client = UvicornPanelClient(base_url='http://127.0.0.1:9',
                                    transport=httpx.MockTransport(lambda r: httpx.Response(401)))
        try:
            return await client.get('/admin/list')
        finally:
            await client.aclose()
    r = asyncio.run(go())
    assert r.status_code == 401 and calls == []
