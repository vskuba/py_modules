"""Тесты tests_db: подмена адреса базы, фиксация на модуле, порядок уборки — без сети и без .env.

Здесь нет ничего живого: DNS заглушается, слои .env подменяются фейковыми модулями,
фоновые задачи — чистый asyncio. Поэтому тесты бегут и в контейнере, и на хосте.
"""
import asyncio
import os
import socket
import sys
import types

import tests_.tests_db as db


# ————— адрес —————


def test_reachable_swaps_host_when_name_does_not_resolve(monkeypatch):
    """Имя из compose на хосте не резолвится — вступает адрес на 127.0.0.1 и публикованный порт."""
    monkeypatch.setattr(db, 'tests_db_env_load', lambda: None)
    monkeypatch.setattr(socket, 'getaddrinfo', _never_resolves)
    monkeypatch.setenv('MYSQL_HOST', 'dating_mysql')
    monkeypatch.setenv('MYSQL_PORT_HOST', '33071')

    assert db.tests_db_reachable() is True
    assert os.environ['MYSQL_HOST'] == '127.0.0.1'
    assert os.environ['MYSQL_PORT'] == '33071'


def test_reachable_keeps_address_when_name_resolves(monkeypatch):
    """В контейнере имя резолвится — ничего не подменяем, ответ False."""
    monkeypatch.setattr(db, 'tests_db_env_load', lambda: None)
    monkeypatch.setattr(socket, 'getaddrinfo', _resolves)
    monkeypatch.setenv('MYSQL_HOST', 'dating_mysql')
    monkeypatch.delenv('MYSQL_PORT', raising=False)

    assert db.tests_db_reachable() is False
    assert os.environ['MYSQL_HOST'] == 'dating_mysql'
    assert 'MYSQL_PORT' not in os.environ


def test_reachable_falls_to_default_port_without_published_one(monkeypatch):
    """Опубликованного порта (MYSQL_PORT_HOST) нет — берется дефолт из аргумента."""
    monkeypatch.setattr(db, 'tests_db_env_load', lambda: None)
    monkeypatch.setattr(socket, 'getaddrinfo', _never_resolves)
    monkeypatch.delenv('MYSQL_PORT_HOST', raising=False)

    assert db.tests_db_reachable(default_port='3308') is True
    assert os.environ['MYSQL_PORT'] == '3308'


def test_reachable_pins_module_address_too(monkeypatch):
    """Тот же адрес фиксируется на уже импортированном модуле, а не только в env."""
    module = types.SimpleNamespace(host='mysql', port=3306)
    monkeypatch.setitem(sys.modules, 'mysql_.mysql_', module)
    monkeypatch.setattr(db, 'tests_db_env_load', lambda: None)
    monkeypatch.setattr(socket, 'getaddrinfo', _never_resolves)
    monkeypatch.setenv('MYSQL_PORT_HOST', '33071')

    assert db.tests_db_reachable() is True
    assert (module.host, module.port) == ('127.0.0.1', 33071)


# ————— фиксация на модуле —————


def test_pin_writes_host_and_numeric_port(monkeypatch):
    """Модуль, уже читающий адрес на импорте, получает новый адрес числом."""
    module = types.SimpleNamespace(host='mysql', port=3306)
    monkeypatch.setitem(sys.modules, 'mysql_.mysql_', module)

    db.tests_db_pin('127.0.0.1', '33071')

    assert module.host == '127.0.0.1'
    assert isinstance(module.port, int)
    assert module.port == 33071


def test_pin_silent_when_db_module_not_imported(monkeypatch):
    """Модуля базы еще нет в sys.modules — фиксация молча пропускается, не падает."""
    monkeypatch.delitem(sys.modules, 'mysql_.mysql_', raising=False)

    db.tests_db_pin('127.0.0.1', '3306')


# ————— слои .env —————


def test_env_load_lays_both_layers_in_order(monkeypatch):
    """Сначала .env, поверх .env.local, оба поверх окружения — как в config.config."""
    calls: list = []
    dotenv = types.ModuleType('dotenv')
    dotenv.load_dotenv = lambda path, override: calls.append((path, override))
    cfg = types.ModuleType('config.config')
    cfg.ENV_PATH, cfg.ENV_LOCAL_PATH = '/inst/.env', '/inst/.env.local'
    monkeypatch.setitem(sys.modules, 'dotenv', dotenv)
    monkeypatch.setitem(sys.modules, 'config.config', cfg)

    db.tests_db_env_load()

    assert calls == [('/inst/.env', True), ('/inst/.env.local', True)]


def test_env_load_silent_without_dotenv(monkeypatch):
    """Сьют, которому python-dotenv не нужен, не обязан его ставить."""
    monkeypatch.setitem(sys.modules, 'dotenv', None)

    db.tests_db_env_load()


# ————— уборка —————


def test_after_stops_tasks_before_pool_close(monkeypatch):
    """Сначала фоновые задачи, потом пул: наоборот — сьют висит, см. доктринг модуля."""
    order: list = []

    async def fake_stop():
        order.append('tasks')

    async def fake_close():
        order.append('pool')

    pool = types.ModuleType('mysql_.mysql_')
    pool.mysql_pool_close = fake_close
    monkeypatch.setitem(sys.modules, 'mysql_.mysql_', pool)
    monkeypatch.setattr(db, 'tests_db_tasks_stop', fake_stop)

    asyncio.run(db.tests_db_after())

    assert order == ['tasks', 'pool']


def test_tasks_stop_cancels_and_awaits_background_tasks():
    """Отмененные задачи дождены на месте: свиста после зеленой сьюты не будет."""
    async def scenario():
        async def idle():
            await asyncio.sleep(3600)

        tasks = [asyncio.ensure_future(idle()) for _ in range(3)]
        await asyncio.sleep(0)  # задачи успели стартовать и сесть в await
        await db.tests_db_tasks_stop()
        return tasks

    tasks = asyncio.run(scenario())
    assert len(tasks) == 3 and all(task.cancelled() for task in tasks)


def test_tasks_stop_silent_when_nothing_to_cancel():
    """Фона нет — уборка ничего не выдумывает и не висит."""
    async def scenario():
        await db.tests_db_tasks_stop()
        return 'reached'

    assert asyncio.run(scenario()) == 'reached'


# ————— служебное —————


def _never_resolves(host, port=None, **kwargs):
    raise socket.gaierror('имя не резолвится')


def _resolves(host, port=None, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (host, 0))]
