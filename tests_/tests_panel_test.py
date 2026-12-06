"""Тесты tests_panel: клиент, кэш сессий на прогон и порт панели — без сети.

Живой панели нет: вход подменяет фейк uvicorn_panel_login, а проверка живости
куки — фейковым клиентом со скриптованным кодом ответа. Настоящий httpx
создается только для проверки его настроек и закрывается на месте.
"""
import asyncio
import types

import pytest

import tests_.tests_panel as panel


# ————— клиент —————


def test_client_does_not_follow_redirects():
    """Панель отказывает переходом на вход; идущий по переходу клиент зеленеет впустую."""
    client = panel.tests_panel_client(base_url='http://127.0.0.1:9')
    try:
        assert client.follow_redirects is False
        assert client.timeout.read == panel.TESTS_PANEL_TIMEOUT
    finally:
        _close(client)


def test_client_passes_cookies_and_base_url_through():
    """Куки и адрес доезжают до httpx как даны; без кук — клиент анонимный."""
    client = panel.tests_panel_client(cookies={'session': 'abc'}, base_url='http://127.0.0.1:9')
    try:
        assert client.cookies.get('session') == 'abc'
        assert str(client.base_url).rstrip('/') == 'http://127.0.0.1:9'
    finally:
        _close(client)


def test_client_timeout_override(monkeypatch):
    """Долгую ручку зовут со своим таймаутом; ноль — значит дефолт константы."""
    client = panel.tests_panel_client(timeout=5.0)
    try:
        assert client.timeout.read == 5.0
    finally:
        _close(client)


# ————— вход и кэш сессий —————


def test_first_login_enters_once_and_caches(sessions, monkeypatch):
    """Первый вход — один uvicorn_panel_login на пару «адрес, логин»; кука в кэше."""
    logins: list = []
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))
    monkeypatch.setattr(panel, 'tests_panel_client', _no_client)

    cookies = asyncio.run(panel.tests_panel_login('admin', 'pw', base_url='http://p:8000'))

    assert cookies == {'sid': 'fresh1'}
    assert logins == [('http://p:8000', 'admin', 'pw')]
    assert sessions[('http://p:8000', 'admin')] == cookies


def test_live_session_reused_without_relogin(sessions, monkeypatch):
    """Кука в кэше и probe отвечает 200 — вход не повторяем, экономим 309 мс."""
    sessions[('http://p:8000', 'admin')] = {'sid': 'old'}
    logins: list = []
    seen = {'probes': []}
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))
    monkeypatch.setattr(panel, 'tests_panel_client', _probe_client(200, seen))

    cookies = asyncio.run(panel.tests_panel_login('admin', 'pw', base_url='http://p:8000'))

    assert cookies == {'sid': 'old'} and logins == []
    assert seen == {'probes': ['/auth/me'], 'cookies': {'sid': 'old'}}


def test_dead_session_triggers_relogin(sessions, monkeypatch):
    """Probe ответил не 200 — сессия мертва, входим заново и обновляем кэш."""
    sessions[('http://p:8000', 'admin')] = {'sid': 'stale'}
    logins: list = []
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))
    monkeypatch.setattr(panel, 'tests_panel_client', _probe_client(401, {'probes': []}))

    cookies = asyncio.run(panel.tests_panel_login('admin', 'pw', base_url='http://p:8000'))

    assert logins == [('http://p:8000', 'admin', 'pw')]
    assert cookies == {'sid': 'fresh1'}
    assert sessions[('http://p:8000', 'admin')] == {'sid': 'fresh1'}


def test_probe_route_is_overridable(sessions, monkeypatch):
    """Дешевую ручку проверки можно сменить аргументом — скриптованный путь доехал."""
    sessions[('http://x:1', 'u')] = {'sid': 's'}
    seen = {'probes': []}
    monkeypatch.setattr(panel, 'tests_panel_client', _probe_client(200, seen))

    asyncio.run(panel.tests_panel_login('u', 'p', base_url='http://x:1', probe='/whoami'))

    assert seen['probes'] == ['/whoami']


def test_each_url_and_login_cached_separately(sessions, monkeypatch):
    """Пары «адрес, логин» — разные ключи: третий тот же вход из кэша, не заново."""
    logins: list = []
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))
    monkeypatch.setattr(panel, 'tests_panel_client', _probe_client(200, {'probes': []}))

    async def scenario():
        return (await panel.tests_panel_login('root', 'pw1', base_url='http://p:1'),
                await panel.tests_panel_login('admin', 'pw2', base_url='http://p:1'),
                await panel.tests_panel_login('root', 'pw1', base_url='http://p:1'))

    first, _second, third = asyncio.run(scenario())

    assert logins == [('http://p:1', 'root', 'pw1'), ('http://p:1', 'admin', 'pw2')]
    assert third == first == {'sid': 'fresh1'}


def test_forget_drops_cached_sessions(sessions, monkeypatch):
    """Забытые сессии — снова один вход: разовым скриптам нужен чистый старт."""
    logins: list = []
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))

    asyncio.run(panel.tests_panel_login('u', 'p', base_url='http://p:1'))
    panel.tests_panel_forget()
    assert sessions == {}
    asyncio.run(panel.tests_panel_login('u', 'p', base_url='http://p:1'))

    assert len(logins) == 2


def test_default_url_comes_from_constant(sessions, monkeypatch):
    """Без base_url — адрес из TESTS_PANEL_URL: env читается один раз на прогон."""
    monkeypatch.setattr(panel, 'TESTS_PANEL_URL', 'http://localhost:8123')
    logins: list = []
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login(logins))

    asyncio.run(panel.tests_panel_login('u', 'p'))

    assert logins == [('http://localhost:8123', 'u', 'p')]
    assert ('http://localhost:8123', 'u') in sessions


# ————— клиент с сессией —————


def test_as_returns_client_carrying_session_cookies(sessions, monkeypatch):
    """tests_panel_as = вход + клиент: куки учётки доехали до httpx."""
    monkeypatch.setattr(panel, 'uvicorn_panel_login', _fake_login([]))
    made: dict = {}

    def fake_client(cookies=None, base_url='', timeout=0):
        made.update(cookies=cookies, base_url=base_url)
        return types.SimpleNamespace(role='client')

    monkeypatch.setattr(panel, 'tests_panel_client', fake_client)

    client = asyncio.run(panel.tests_panel_as('op', 'pw', base_url='http://p:1'))

    assert client.role == 'client'
    assert made == {'cookies': {'sid': 'fresh1'}, 'base_url': 'http://p:1'}


# ————— порт панели —————


def test_port_from_urls_with_port():
    """Порт из адреса с портом — и с путем, и без: путь за портом не мешает."""
    assert panel.tests_panel_port('http://127.0.0.1:8000') == 8000
    assert panel.tests_panel_port('http://panel.local:8123/api') == 8123


def test_port_from_default_constant(monkeypatch):
    """Без args — порт той установки, куда ходит прогон."""
    monkeypatch.setattr(panel, 'TESTS_PANEL_URL', 'http://localhost:8000')

    assert panel.tests_panel_port() == 8000


@pytest.mark.xfail(strict=True, reason='BUG: запасной порт 80 в tests_panel_port недосягаем — '
                                       'rsplit режет двоеточие схемы: адрес http(s) без порта валит ValueError')
def test_port_falls_back_to_80_when_url_has_no_port():
    assert panel.tests_panel_port('https://panel.example.com') == 80


# ————— служебное —————


@pytest.fixture
def sessions(monkeypatch):
    """Свежий кэш сессий на тест: порядок файлов не должен решать, входился ли «до»."""
    store: dict = {}
    monkeypatch.setattr(panel, '_sessions', store)

    return store


def _close(client):
    """Доктринг обещает незакрытый клиент — закрываем здесь, вручную."""
    async def drain():
        await client.aclose()

    asyncio.run(drain())


def _fake_login(calls):
    """Подмена uvicorn_panel_login: помнит вызовы, выдаёт свежую куку за каждый."""
    async def login(url, username, password):
        calls.append((url, username, password))
        return {'sid': f'fresh{len(calls)}'}

    return login


def _probe_client(status, seen):
    """Фабрика клиентов для проверки живости: get() помнит маршрут и отдаёт status."""
    def client(cookies=None, base_url='', timeout=0):
        seen['cookies'] = cookies

        class _Http:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, probe):
                seen['probes'].append(probe)
                return types.SimpleNamespace(status_code=status)

        return _Http()

    return client


def _no_client(cookies=None, base_url='', timeout=0):
    raise AssertionError('при первом входе клиента быть не должно')
