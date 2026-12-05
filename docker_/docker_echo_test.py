"""Тесты `docker_echo`: путь внутри контейнера, вердикт «видит ли правку», код выхода — офлайн.

`compose_x` — единственная дверь к docker, она подменена. Проверяется своё: склейка
`app_dir + путь`, разбор stdout grep'а в число/None по коду возврата, ответ на
отсутствие файла и то, что CLI считает признаки, которых контейнер не увидел.
"""
import json
import runpy
import sys

import pytest

import docker_.compose_x as cx
import docker_.docker_echo as de


def _fake_x(responses):
    """Подмена `compose_x`: ответ по признаку из cmd; помнит вызовы (service, cmd)."""
    calls = []

    def fake(service, cmd, **kw):
        calls.append((service, cmd))
        marker = cmd[3]
        return responses.get(marker, {'code': 0, 'output': '0\n', 'error': ''})
    return fake, calls


def test_echo_maps_project_path_into_container(monkeypatch):
    """Путь проекта кладётся под app_dir без двойных слэшей; grep зовётся с -c -e."""
    fake, calls = _fake_x({'ge=1': {'code': 0, 'output': '2\n', 'error': ''}})
    monkeypatch.setattr(de, 'compose_x', fake)
    got = de.docker_echo('svc/pkg/model.py', ['ge=1'], service='persona_uvicorn')
    assert got == {'file': 'svc/pkg/model.py', 'service': 'persona_uvicorn',
                   'matches': {'ge=1': 2}}
    assert calls == [('persona_uvicorn',
                      ['grep', '-c', '-e', 'ge=1', '/app/svc/pkg/model.py'])]


def test_echo_app_dir_trailing_slash_not_doubled(monkeypatch):
    """`app_dir='/srv/app/'` и путь с ведущим `/` склеиваются в один нормальный путь."""
    fake, calls = _fake_x({})
    monkeypatch.setattr(de, 'compose_x', fake)
    de.docker_echo('/model.py', ['x'], service='s', app_dir='/srv/app/')
    assert calls[0][1][-1] == '/srv/app/model.py'


# ————— вердикт из кода возврата и stdout grep'а —————


def test_echo_no_match_counts_zero_not_none(monkeypatch):
    """grep rc=1 с «0» — признак живёт в файле, просто ноль совпадений: это 0, не None."""
    fake, _ = _fake_x({'steps': {'code': 1, 'output': '0\n', 'error': ''}})
    monkeypatch.setattr(de, 'compose_x', fake)
    assert de.docker_echo('a.py', ['steps'], service='s')['matches'] == {'steps': 0}


def test_echo_missing_file_is_null(monkeypatch):
    """grep rc=2 («нет такого файла») — правка невидима: null, а не ноль."""
    fake, _ = _fake_x({'x': {'code': 2, 'output': '', 'error': 'No such file'}})
    monkeypatch.setattr(de, 'compose_x', fake)
    assert de.docker_echo('gone.py', ['x'], service='s')['matches'] == {'x': None}


def test_echo_timeout_is_null_not_garbage_number(monkeypatch):
    """rc=-1 (таймаут/no docker) и нечисловой stdout — null; число из мусора не выдумываем."""
    fake, _ = _fake_x({'x': {'code': -1, 'output': '', 'error': 'не ответил'}})
    monkeypatch.setattr(de, 'compose_x', fake)
    assert de.docker_echo('a.py', ['x'], service='s')['matches'] == {'x': None}

    fake, _ = _fake_x({'x': {'code': 0, 'output': 'Binary file matches\n', 'error': ''}})
    monkeypatch.setattr(de, 'compose_x', fake)
    assert de.docker_echo('a.py', ['x'], service='s')['matches'] == {'x': None}


def test_echo_counts_every_marker_independently(monkeypatch):
    """Несколько признаков — счётчики раздельные, порядок ключей как в запросе."""
    fake, _ = _fake_x({'a': {'code': 0, 'output': '3\n', 'error': ''},
                       'b': {'code': 2, 'output': '', 'error': 'gone'}})
    monkeypatch.setattr(de, 'compose_x', fake)
    got = de.docker_echo('a.py', ['a', 'b'], service='s')
    assert got['matches'] == {'a': 3, 'b': None}
    assert list(got['matches']) == ['a', 'b']


# ————— CLI —————


def _cli(monkeypatch, capsys, argv, responses):
    """runpy-прогон модуля: патчим `compose_x` в источнике импорта, docker не нужен."""
    fake, _ = _fake_x(responses)
    sys.modules.pop('docker_.docker_echo', None)
    # runpy-копия делает `from docker_.compose_x import compose_x` — пусть импортирует
    # именно пропатченный экземпляр, даже если кэш sys.modules кто-то почистил до нас
    monkeypatch.setitem(sys.modules, 'docker_.compose_x', cx)
    monkeypatch.setattr(cx, 'compose_x', fake)
    monkeypatch.setattr(sys, 'argv', ['docker_echo'] + argv)
    with pytest.raises(SystemExit) as ex:
        runpy.run_module('docker_.docker_echo', run_name='__main__')
    return ex.value.code, capsys.readouterr().out


def test_cli_exit_counts_unseen_markers(monkeypatch, capsys):
    """Код выхода — сколько признаков контейнер не увидел (0 и null считаются невидимыми)."""
    code, out = _cli(monkeypatch, capsys,
                     ['app/model.py', '--must', 'ge=1', '--must', 'steps',
                      '--must', 'gone', '--service', 'persona_uvicorn'],
                     {'ge=1': {'code': 0, 'output': '2\n', 'error': ''},
                      'steps': {'code': 0, 'output': '0\n', 'error': ''},
                      'gone': {'code': 2, 'output': '', 'error': 'No such file'}})
    assert code == 2                       # steps=0 и gone=null не увидены
    assert json.loads(out)['matches'] == {'ge=1': 2, 'steps': 0, 'gone': None}


def test_cli_all_markers_seen_exits_zero(monkeypatch, capsys):
    fake_code = {'code': 0, 'output': '1\n', 'error': ''}
    code, out = _cli(monkeypatch, capsys,
                     ['app/model.py', '--must', 'ge=1', '--service', 'svc'],
                     {'ge=1': fake_code})
    assert code == 0
    assert json.loads(out) == {'file': 'app/model.py', 'service': 'svc',
                               'matches': {'ge=1': 1}}
