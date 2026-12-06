"""Тесты x402_serve: paywall встраивается в реальный FastAPI-конвейер без живого x402 SDK и сети.

SDK x402 подменён фиктивными модулями (его в окружении нет и на рынке он живой), а
механика starlette — настоящая: middleware обязан сидеть в стеке, гасить запрос до
обработчика при неоплате и пропускать дальше при оплате.
"""
import asyncio
import runpy
import sys
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

import x402_.x402_serve as serve


# ————— фиктивный SDK x402 —————

def _install_fake_x402(monkeypatch, middleware=None):
    """Подмена всех модулей x402: возврат — журнал вызовов в порядке сборки стека.

    `middleware` — что payment_middleware вернёт вместо живой реализации (по умолчанию
    заглушка-маркер); если None, тест проверяет только проводку, не поведение конвейера.
    """
    log = []

    def facilitator_client(*args, **kwargs):
        client = types.SimpleNamespace(kind='facilitator')
        log.append(('client', client))
        return client

    def resource_server(client):
        server = types.SimpleNamespace(kind='server', client=client)
        log.append(('server', server))
        return server

    def register_exact(srv):
        log.append(('register', srv))

    def payment_middleware(routes, srv):
        log.append(('mw', routes, srv))
        return middleware if middleware is not None else _marker_middleware

    def _marker_middleware(request, call_next):
        return 'not-a-real-response'

    mods = {
        'x402': types.ModuleType('x402'),
        'x402.server': types.ModuleType('x402.server'),
        'x402.http': types.ModuleType('x402.http'),
        'x402.http.middleware': types.ModuleType('x402.http.middleware'),
        'x402.http.middleware.fastapi': types.ModuleType('x402.http.middleware.fastapi'),
        'x402.mechanisms': types.ModuleType('x402.mechanisms'),
        'x402.mechanisms.evm': types.ModuleType('x402.mechanisms.evm'),
        'x402.mechanisms.evm.exact': types.ModuleType('x402.mechanisms.evm.exact'),
        'x402.mechanisms.evm.exact.register': types.ModuleType('x402.mechanisms.evm.exact.register'),
    }
    mods['x402.server'].x402ResourceServer = resource_server
    mods['x402.http'].HTTPFacilitatorClient = facilitator_client
    mods['x402.http.middleware.fastapi'].payment_middleware = payment_middleware
    mods['x402.mechanisms.evm.exact.register'].register_exact_evm_server = register_exact
    for name in ('server', 'http', 'mechanisms'):
        setattr(mods['x402'], name, mods[f'x402.{name}'])
    mods['x402.http'].middleware = mods['x402.http.middleware']
    mods['x402.http.middleware'].fastapi = mods['x402.http.middleware.fastapi']
    for name in ('evm',):
        setattr(mods['x402.mechanisms'], name, mods[f'x402.mechanisms.{name}'])
    mods['x402.mechanisms.evm'].exact = mods['x402.mechanisms.evm.exact']
    mods['x402.mechanisms.evm.exact'].register = mods['x402.mechanisms.evm.exact.register']
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return log


ROUTES = {'GET /data': {'accepts': {'scheme': 'exact', 'payTo': '0xdead',
                                    'price': '$0.01', 'network': 'eip155:84532'}}}


def _paywalled_app(monkeypatch, middleware):
    """Настоящий FastAPI-апп с одним маршрутом, завёрнутый в paywall поверх фиктивного SDK."""
    _install_fake_x402(monkeypatch, middleware=middleware)
    hit = []
    app = FastAPI()

    @app.get('/data')
    async def data():
        hit.append(1)
        return {'downloads': 42}

    wrapped = serve.x402_serve_wrap(app, ROUTES)
    assert wrapped is app, 'wrap обязан вернуть тот же app'
    return app, hit


# ————— проводка wrap —————

def test_wrap_attaches_paywall_middleware_and_returns_same_app(monkeypatch):
    """app возвращается тот же, а в стек вписан BaseHTTPMiddleware-обёртка челленджа."""
    _install_fake_x402(monkeypatch)
    app = FastAPI()
    wrapped = serve.x402_serve_wrap(app, ROUTES)
    assert wrapped is app
    entries = [e for e in app.user_middleware
               if isinstance(e.cls, type) and issubclass(e.cls, BaseHTTPMiddleware)]
    assert len(entries) == 1
    assert entries[0].cls.__name__ == '_X402Paywall'


def test_wrap_builds_facilitator_server_and_registers_exact_once(monkeypatch):
    """Порядок сборки: facilitator → resource server на нём → exact-EVM на сервере."""
    log = _install_fake_x402(monkeypatch)
    serve.x402_serve_wrap(FastAPI(), ROUTES)
    steps = [step[0] for step in log]
    assert steps == ['client', 'server', 'register', 'mw']
    client = log[0][1]
    server = log[1][1]
    assert server.client is client, 'server обязан строиться на том же facilitator-клиенте'
    assert log[2][1] is server, 'exact-EVM регистрируется на том же сервере'


def test_wrap_passes_routes_dict_to_payment_middleware_by_identity(monkeypatch):
    """routes доезжают до middleware тем же объектом — их никто не переписал на лету."""
    log = _install_fake_x402(monkeypatch)
    serve.x402_serve_wrap(FastAPI(), ROUTES)
    mw_step = [step for step in log if step[0] == 'mw'][0]
    assert mw_step[1] is ROUTES
    assert mw_step[2] is log[1][1]


def test_dispatch_returns_middleware_verdict_and_does_not_call_handler(monkeypatch):
    """dispatch — только `await mw(request, call_next)`: вердикт middleware идёт наружу
    как есть, обработчик вызывается исключительно по решению mw, а не по умолчанию."""
    seen = {}
    verdict = object()

    async def fake_mw(request, call_next):
        seen['request'] = request
        seen['call_next'] = call_next
        return verdict

    _install_fake_x402(monkeypatch, middleware=fake_mw)
    app = FastAPI()
    serve.x402_serve_wrap(app, ROUTES)
    paywall_cls = next(e.cls for e in app.user_middleware
                       if e.cls.__name__ == '_X402Paywall')
    instance = paywall_cls(app=None)
    request, call_next = object(), object()
    out = asyncio.run(instance.dispatch(request, call_next))
    assert out is verdict, 'ответ middleware обязан уходить наружу без подмен'
    assert seen['request'] is request and seen['call_next'] is call_next


# ————— поведение в настоящем конвейере starlette —————

def test_unpaid_request_gets_402_and_handler_never_runs(monkeypatch):
    """Без оплаты — 402 с заголовком payment-required из middleware, маршрут не тронут."""
    async def block(request, call_next):
        return Response(status_code=402,
                        headers={'payment-required': 'eyJleHBlY3RzIjoidXMifQ=='})

    app, hit = _paywalled_app(monkeypatch, middleware=block)
    with TestClient(app) as client:
        resp = client.get('/data')
    assert resp.status_code == 402
    assert 'payment-required' in resp.headers
    assert hit == [], 'неоплаченный запрос не обязан доходить до обработчика'


def test_paid_request_passes_through_to_handler(monkeypatch):
    """С оплатой middleware зовёт call_next — обработчик отвечает как обычно."""
    async def let_pass(request, call_next):
        return await call_next(request)

    app, hit = _paywalled_app(monkeypatch, middleware=let_pass)
    with TestClient(app) as client:
        resp = client.get('/data')
    assert resp.status_code == 200
    assert resp.json() == {'downloads': 42}
    assert hit == [1]


# ————— демо и CLI —————

def _stub_uvicorn(monkeypatch):
    captured = {}

    def fake_run(app, host=None, port=None, log_level=None):
        captured.update(app=app, host=host, port=port, log_level=log_level)

    import uvicorn
    monkeypatch.setattr(uvicorn, 'run', fake_run)
    return captured


def _run_cli(monkeypatch, argv):
    """`python -m x402_.x402_serve ...` внутри процесса: __main__-ветка исполняется заново,
    живой SDK не трогаем — он подменён в sys.modules."""
    monkeypatch.delitem(sys.modules, 'x402_.x402_serve', raising=False)
    monkeypatch.setattr(sys, 'argv', argv)
    runpy.run_module('x402_.x402_serve', run_name='__main__')


def test_demo_listens_on_loopback_with_custom_port(monkeypatch):
    """Демо: uvicorn зовётся на 127.0.0.1 с переданным портом, app — уже с paywall'ом."""
    _install_fake_x402(monkeypatch)
    captured = _stub_uvicorn(monkeypatch)
    serve.x402_serve_demo(port=7777)
    assert captured['host'] == '127.0.0.1'
    assert captured['port'] == 7777
    assert captured['app'] is not None
    assert any(e.cls.__name__ == '_X402Paywall' for e in captured['app'].user_middleware)


def test_cli_default_port_is_8137(monkeypatch):
    """`python -m x402_.x402_serve demo` без --port — 8137, как в докстринге."""
    _install_fake_x402(monkeypatch)
    captured = _stub_uvicorn(monkeypatch)
    _run_cli(monkeypatch, ['x402_serve', 'demo'])
    assert captured['port'] == 8137


def test_cli_rejects_unknown_command(monkeypatch):
    """Единственная команда — demo; за её пределами argparse выходит с ошибкой."""
    with pytest.raises(SystemExit):
        _run_cli(monkeypatch, ['x402_serve', 'charge'])
