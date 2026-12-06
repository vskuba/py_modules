"""Тесты `uvicorn_dev`: ожидание /health и рестарт compose-сервиса — офлайн, без docker.

Docker и HTTP заменяются подделками: проверяется разбор `compose ps --format json`
(JSONL с мусором и полем Names вместо Service), выбор команды restart/up, и цикл
ожидания здоровья — успех после неудачной попытки и явный отказ по таймауту.
"""
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import project_.project_ as project_mod
import uvicorn_.uvicorn_dev as dev
import uvicorn_.uvicorn_panel as panel_mod


class _Resp:
    def __init__(self, status_code):
        self.status_code = status_code
        self.is_success = 200 <= status_code < 300


def _pool(monkeypatch, statuses):
    """Подмена http_pool_client: GET отвечает кодами из `statuses` по очереди."""
    asked = []

    class _Client:
        async def get(self, url):
            asked.append(url)
            return _Resp(statuses[min(len(asked) - 1, len(statuses) - 1)])

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_client(timeout=10, **kw):
        yield _Client()

    monkeypatch.setattr(dev, 'http_pool_client', fake_client)
    return asked


def test_uvicorn_dev_health_returns_base_on_first_success(monkeypatch):
    """Панель отвечает сразу — base url возвращается как есть, срезанный слэш."""
    asked = _pool(monkeypatch, [200])
    got = asyncio.run(dev.uvicorn_dev_health('http://127.0.0.1:8011/'))
    assert got == 'http://127.0.0.1:8011'
    assert asked == ['http://127.0.0.1:8011/health']


def test_uvicorn_dev_health_falls_back_to_panel_base(monkeypatch):
    """Base не назван — адрес берётся у `uvicorn_panel_base`, health зовёт его."""
    asked = _pool(monkeypatch, [200])
    async def fake_base():
        return 'http://127.0.0.1:8012/'
    monkeypatch.setattr(panel_mod, 'uvicorn_panel_base', fake_base)
    assert asyncio.run(dev.uvicorn_dev_health()) == 'http://127.0.0.1:8012'
    assert asked == ['http://127.0.0.1:8012/health']


def test_uvicorn_dev_health_retries_until_healthy(monkeypatch):
    """Первый запрос в ещё не поднявшийся uvicorn не токен, а попытка: ждём дальше."""
    asked = _pool(monkeypatch, [502, 404, 200])
    assert asyncio.run(dev.uvicorn_dev_health('http://h:1', timeout=5)) == 'http://h:1'
    assert len(asked) == 3


def test_uvicorn_dev_health_timeout_raises_with_reason(monkeypatch):
    """За `timeout` здоровья нет — TimeoutError, названный адрес и последняя причина."""
    _pool(monkeypatch, [503])
    with pytest.raises(TimeoutError) as e:
        asyncio.run(dev.uvicorn_dev_health('http://h:1', timeout=0))
    assert 'http://h:1' in str(e.value) and 'HTTP 503' in str(e.value)


def test_uvicorn_dev_health_timeout_names_exception(monkeypatch):
    """Connection refused по дороге к панели — причина в тексте отказа, не пусто."""
    class _Client:
        async def get(self, url):
            raise ConnectionError('отказ соединения')

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_client(timeout=10, **kw):
        yield _Client()

    monkeypatch.setattr(dev, 'http_pool_client', fake_client)
    with pytest.raises(TimeoutError) as e:
        asyncio.run(dev.uvicorn_dev_health('http://h:1', timeout=0))
    assert 'отказ соединения' in str(e.value)


# ————— рестарт сервиса —————

def _compose(monkeypatch, rows, root=Path('/proj/main'), restart_rc=0):
    """Подмена subprocess: `compose ps` отдаёт JSONL строк, рестарт пишется в вызовы."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        if 'ps' in cmd:
            out = '\n'.join(json.dumps(r) if isinstance(r, dict) else str(r) for r in rows)
            return subprocess.CompletedProcess(cmd, 0, out, '')
        return subprocess.CompletedProcess(cmd, restart_rc, '', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(project_mod, 'project_main_root', lambda _ignored=None: root)
    health = []
    async def fake_health(base='', timeout=30):
        health.append(timeout)
        return 'http://127.0.0.1:8011'
    monkeypatch.setattr(dev, 'uvicorn_dev_health', fake_health)
    return calls, health


def test_uvicorn_dev_up_restarts_found_service(monkeypatch):
    """Сервис найден по подстроке — его рестартанут и вернут адрес здоровой панели."""
    calls, health = _compose(monkeypatch, [{'Service': 'app-uvicorn-1'}])
    got = asyncio.run(dev.uvicorn_dev_up('uvicorn'))
    assert got == 'http://127.0.0.1:8011'
    assert calls[1][0] == ['docker', 'compose', 'restart', 'app-uvicorn-1']
    assert health == [30]


def test_uvicorn_dev_up_without_restart_does_up_dash_d(monkeypatch):
    """`restart=False` — контейнер ещё стоит мёртвым: `up -d`, а не рестарт."""
    calls, _ = _compose(monkeypatch, [{'Service': 'app-uvicorn-1'}])
    asyncio.run(dev.uvicorn_dev_up('uvicorn', restart=False))
    assert calls[1][0] == ['docker', 'compose', 'up', '-d', 'app-uvicorn-1']


def test_uvicorn_dev_up_skips_garbage_lines_and_uses_names(monkeypatch):
    """JSONL с мусорными строками и сервис без Service — имя берётся из Names."""
    calls, _ = _compose(monkeypatch, ['not json', '', {'Names': ['solo-uvicorn-x']}])
    asyncio.run(dev.uvicorn_dev_up('uvicorn'))
    assert calls[1][0] == ['docker', 'compose', 'restart', 'solo-uvicorn-x']


def test_uvicorn_dev_up_missing_service_raises_before_restart(monkeypatch):
    """Сервиса с такой подстрокой нет — RuntimeError до всякого рестарта."""
    calls, _ = _compose(monkeypatch, [{'Service': 'nginx'}])
    with pytest.raises(RuntimeError) as e:
        asyncio.run(dev.uvicorn_dev_up('uvicorn'))
    assert 'нет сервиса' in str(e.value)
    assert len(calls) == 1        # до рестарта дело не дошло


def test_uvicorn_dev_up_asks_compose_from_main_root(monkeypatch):
    """Compose помнит проект от каталога подъёма — спрашиваем у основной выкладки."""
    calls, _ = _compose(monkeypatch, [{'Service': 'app-uvicorn-1'}], root=Path('/main/root'))
    asyncio.run(dev.uvicorn_dev_up('uvicorn'))
    assert calls[0][1]['cwd'] == '/main/root'
