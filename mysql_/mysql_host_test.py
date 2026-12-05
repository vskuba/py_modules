"""`mysql_host_test`: поиск рабочего адреса базы — docker и `.env` подставлены.

Стратегия офлайн: docker и сеть — это `subprocess.run`, `net_port_free` и
`config_setting`; все три подменяются. Разбор строки портов, порядок поиска
контейнера и ветки `mysql_host_address` — своя логика, её и проверяем.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_host as mod


# ————— порт наружу из строки docker —————


def test_port_parse_finds_published():
    assert mod._port_parse('33060/tcp, 0.0.0.0:3302->3306/tcp, [::]:3302->3306/tcp',
                           3306) == 3302


def test_port_parse_not_published_is_zero():
    assert mod._port_parse('3306/tcp', 3306) == 0
    assert mod._port_parse('0.0.0.0:33060->3306/tcp', 3307) == 0


# ————— список контейнеров —————


def test_docker_ps_parses_three_fields(monkeypatch):
    monkeypatch.setattr(mod, 'project_main_root', lambda root='': '/proj')
    seen = {}

    def fake_run(command, **kw):
        seen['command'] = command
        return SimpleNamespace(returncode=0, stdout='db-1\tdb\t0.0.0.0:3302->3306/tcp\nобрывок\n',
                               stderr='')

    monkeypatch.setattr(mod.subprocess, 'run', fake_run)
    rows = mod._docker_ps()

    assert rows == [('db-1', 'db', '0.0.0.0:3302->3306/tcp')]  # строка без трёх полей — мусор
    assert f'label={mod.MYSQL_HOST_LABEL_DIR}=/proj' in seen['command']


def test_docker_ps_silent_on_trouble(monkeypatch):
    # Docker может не быть вовсе — это не авария, а «контейнеров нет».
    monkeypatch.setattr(mod, 'project_main_root', lambda root='': '/proj')

    def boom(*a, **kw):
        raise OSError('нет docker')

    monkeypatch.setattr(mod.subprocess, 'run', boom)
    assert mod._docker_ps() == []

    monkeypatch.setattr(mod.subprocess, 'run',
                        lambda *a, **kw: SimpleNamespace(returncode=1, stdout='', stderr='nope'))
    assert mod._docker_ps() == []


def test_container_find_prefers_named_service(monkeypatch):
    monkeypatch.setattr(mod, '_docker_ps', lambda root='': [
        ('proj-x-1', 'other', '0.0.0.0:3301->3306/tcp'),
        ('proj-db-1', 'db', '0.0.0.0:3302->3306/tcp'),
    ])
    assert mod._container_find('db', 3306) == ('proj-db-1', 3302)


def test_container_find_falls_back_to_any_of_project(monkeypatch):
    # Сервис переименовали — ищем любой контейнер проекта с этим портом.
    monkeypatch.setattr(mod, '_docker_ps',
                        lambda root='': [('proj-x-1', 'other', '0.0.0.0:3301->3306/tcp')])
    assert mod._container_find('db', 3306) == ('proj-x-1', 3301)


def test_container_find_empty_when_port_hidden(monkeypatch):
    monkeypatch.setattr(mod, '_docker_ps', lambda root='': [('p-1', 'db', '3306/tcp')])
    assert mod._container_find('db', 3306) == ()


# ————— рабочий адрес —————


def test_address_keeps_env_when_answers(monkeypatch):
    _env(monkeypatch, {'MYSQL_HOST': 'db-host', 'MYSQL_PORT': '3307'})
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: True)

    assert mod.mysql_host_address() == ('db-host', 3307)


def test_address_falls_to_published_port(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: False)
    monkeypatch.setattr(mod, '_published_port', lambda *a, **kw: 3302)

    assert mod.mysql_host_address() == ('127.0.0.1', 3302)


def test_address_raises_when_nothing_found(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(mod, 'mysql_host_reachable', lambda *a, **kw: False)
    monkeypatch.setattr(mod, '_published_port', lambda *a, **kw: 0)
    monkeypatch.setattr(mod, 'project_main_root', lambda root='': '/proj')
    with pytest.raises(RuntimeError, match='База недоступна.*Поднят ли compose'):
        mod.mysql_host_address()


def test_reachable_is_inverted_port_free(monkeypatch):
    seen = {}

    def free(port, host='', timeout=2.0):
        seen.update(port=port, host=host)
        return False  # порт занят — значит кто-то слушает

    monkeypatch.setattr(mod, 'net_port_free', free)
    assert mod.mysql_host_reachable('h', 3306) is True
    assert seen == {'port': 3306, 'host': 'h'}


def test_container_name_or_empty(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(mod, '_container_find', lambda *a, **kw: ('proj-db-1', 3302))
    assert mod.mysql_host_container() == 'proj-db-1'

    monkeypatch.setattr(mod, '_container_find', lambda *a, **kw: ())
    assert mod.mysql_host_container() == ''


# ————— помощники —————


def _fail(what):
    raise what


def _env(monkeypatch, values=None):
    """`.env`-подставка: ключи MySQL берём из словаря, прочее — молчание."""
    values = values or {}

    def setting(key, default='', root=''):
        return values.get(key, default)

    monkeypatch.setattr(mod, 'config_setting', setting)
