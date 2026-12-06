"""Тесты пула транспорта: транспорт живёт по loop+proxy, клиент из пула его не закрывает (без сети)."""
import asyncio

import pytest

import http_.http_pool as pool
from http_.http_pool import http_pool_client, http_pool_transport


@pytest.fixture
def fresh(monkeypatch):
    """Пустой реестр на тест: счёт чистый, после теста monkeypatch вернёт настоящий."""
    monkeypatch.setattr(pool, '_transports', {})


def test_same_loop_same_proxy_reuses_transport(fresh):
    async def probe():
        return http_pool_transport('http://1.2.3.4:8080'), http_pool_transport('http://1.2.3.4:8080')

    t1, t2 = asyncio.run(probe())
    assert t1 is t2                                   # рукопожатие один раз, не на каждый клиент


def test_proxy_is_part_of_key(fresh):
    async def probe():
        return (http_pool_transport('http://a:1'), http_pool_transport('http://b:2'),
                http_pool_transport(''), http_pool_transport(None))

    a, b, empty, none = asyncio.run(probe())
    assert a is not b                                 # разные прокси — разные соединения
    assert empty is none                              # '' и None — один и тот же прямой ход
    assert empty is not a


def test_transport_registered_per_loop(fresh):
    async def probe():
        http_pool_transport('http://a:1')
        return [k for k in pool._transports if k == (id(asyncio.get_running_loop()), 'http://a:1')]

    assert asyncio.run(probe())                       # ключ — (loop, прокси), не только прокси


def test_transport_drops_dead_loop(fresh):
    async def probe():
        http_pool_transport('http://a:1')
        pool._transports_drop(id(asyncio.get_running_loop()))
        return dict(pool._transports)

    assert asyncio.run(probe()) == {}                 # мёртвый loop не держит транспорт


def test_client_shares_transport_and_survives_the_block(fresh):
    """Выход из `async with` не обязан закрывать общий транспорт — иначе сдохнет весь пул."""
    async def probe():
        async with http_pool_client(proxy='http://a:1') as client:
            assert client._transport is http_pool_transport('http://a:1')
            assert not client.is_closed
        return client.is_closed

    assert asyncio.run(probe()) is False              # клиент из пула живёт дальше блока


def test_client_passes_kwargs_through(fresh):
    async def probe():
        async with http_pool_client(proxy='', timeout=5.0, cookies={'sid': '1'}) as client:
            return client.timeout.read, dict(client.cookies)

    assert asyncio.run(probe()) == (5.0, {'sid': '1'})
