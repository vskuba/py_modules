"""Тесты раздатчика: подъём/повтор/гашение решают файлы состояния и признаки порта — всё в tmp_path.

Реальных процессов и сокетов нет: `Popen`, порт и `proc_ps_kill` подставные, файлы
состояния переезжают в tmp_path.
"""
import json
import os

import net_.net_serve as net_serve
from net_.net_serve import net_serve_down, net_serve_status, net_serve_up


# ————— ключ и состояние —————

def test_key_is_stable_per_directory(tmp_path):
    """Ключ — 12 hex'ов из sha1 абсолютного пути: один каталог — один ключ."""
    d1, d2 = tmp_path / 'a', tmp_path / 'b'
    d1.mkdir(); d2.mkdir()
    key = net_serve._net_serve_key(str(d1))
    assert key == net_serve._net_serve_key(str(d1))
    assert key != net_serve._net_serve_key(str(d2))
    assert int(key, 16) >= 0 and len(key) == 12


def test_state_read_accepts_only_dicts_with_port(tmp_path, monkeypatch):
    """Битый JSON, список или словарь без порта — состояние отсутствует ({})"""
    _to_tmp(monkeypatch, tmp_path)
    path = _state_path(tmp_path, str(tmp_path))

    path.write_text('{"pid": 1, "port": 8080}')
    assert net_serve._net_serve_state_read(str(tmp_path)) == {'pid': 1, 'port': 8080}
    path.write_text('{битый')
    assert net_serve._net_serve_state_read(str(tmp_path)) == {}
    path.write_text('[1, 2]')
    assert net_serve._net_serve_state_read(str(tmp_path)) == {}
    path.write_text('{"pid": 1}')
    assert net_serve._net_serve_state_read(str(tmp_path)) == {}
    path.unlink()
    assert net_serve._net_serve_state_read(str(tmp_path)) == {}


def test_alive_asks_the_process_not_the_world(monkeypatch):
    """Жив — сигнал 0 без ошибки; умер (ProcessLookupError) — False."""
    def kill(pid, sig):
        assert sig == 0
        if pid == 4242:
            return
        raise ProcessLookupError

    monkeypatch.setattr(net_serve.os, 'kill', kill)
    assert net_serve._net_serve_alive(4242) is True
    assert net_serve._net_serve_alive(1) is False


# ————— up —————

def test_up_without_directory_says_so(tmp_path):
    """Каталога нет — честная ошибка, ничего не поднимается."""
    res = net_serve_up(str(tmp_path / 'нет-такого'))
    assert res['ok'] is False and 'каталога нет' in res['error']


def test_up_reuses_live_server_of_same_directory(tmp_path, monkeypatch):
    """Тот же каталог при живом раздатчике — reused, без нового процесса."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=8111, pid=4242)
    monkeypatch.setattr(net_serve, '_net_serve_alive', lambda pid: True)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: False)
    monkeypatch.setattr(net_serve.subprocess, 'Popen', _boom_popen)

    res = net_serve_up(str(tmp_path))
    assert res == {'ok': True, 'url': 'http://127.0.0.1:8111',
                   'port': 8111, 'pid': 4242, 'reused': True}


def test_up_reuse_refuses_other_port(tmp_path, monkeypatch):
    """Просят другой порт, а каталог уже раздаётся — отказ со ссылкой на down."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=8111, pid=4242)
    monkeypatch.setattr(net_serve, '_net_serve_alive', lambda pid: True)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: False)

    res = net_serve_up(str(tmp_path), port=9999)
    assert res['ok'] is False and ':8111' in res['error'] and ':9999' in res['error']


def test_up_does_not_touch_foreign_holder_of_state_port(tmp_path, monkeypatch):
    """Состояние живо портом, но процесса нет — порт отдали чужим: ошибка, не подмена."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=8111, pid=4242)
    monkeypatch.setattr(net_serve, '_net_serve_alive', lambda pid: False)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: False)

    res = net_serve_up(str(tmp_path))
    assert res['ok'] is False and 'занят не нами' in res['error']


def test_up_refuses_busy_requested_port(tmp_path, monkeypatch):
    """Свежий заход на занятый указанный порт — отказ до всякого Popen."""
    _to_tmp(monkeypatch, tmp_path)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: port != 8123)
    monkeypatch.setattr(net_serve.subprocess, 'Popen', _boom_popen)

    res = net_serve_up(str(tmp_path), port=8123)
    assert res['ok'] is False and 'порт :8123 уже занят' in res['error']


def test_up_spawns_detached_child_and_reports_url(tmp_path, monkeypatch):
    """Подъём: ребёнок отдельной сессией, состояние пишет сам ребёнок — up ждёт порт."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=7777, pid=1)          # мёртвое состояние
    monkeypatch.setattr(net_serve, '_net_serve_alive', lambda pid: False)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: True)
    monkeypatch.setattr(net_serve, 'net_port_wait', lambda port, **kw: True)

    seen = {}

    def popen(args, stdout=None, stderr=None, start_new_session=None):
        seen['args'], seen['session'] = args, start_new_session
        assert not _state_path(tmp_path, str(tmp_path)).exists(), 'старое состояние не снято'
        _write_state(tmp_path, str(tmp_path), port=8123, pid=555)     # ребёнок записался
        return _Proc()

    monkeypatch.setattr(net_serve.subprocess, 'Popen', popen)
    res = net_serve_up(str(tmp_path))

    assert res == {'ok': True, 'url': 'http://127.0.0.1:8123',
                   'port': 8123, 'pid': 555, 'reused': False}
    assert seen['session'] is True
    assert ['-m', net_serve.NET_SERVE_MARK, 'serve', str(tmp_path)] == seen['args'][1:5]


def test_up_reports_child_silence_as_failure(tmp_path, monkeypatch):
    """Ребёнок сдох, состояния нет, лог пуст — «не поднялся: тишина», а не зависание."""
    _to_tmp(monkeypatch, tmp_path)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: True)

    class Dead(_Proc):
        def poll(self):
            return 1

    monkeypatch.setattr(net_serve.subprocess, 'Popen',
                        lambda args, **kw: Dead())
    res = net_serve_up(str(tmp_path))
    assert res['ok'] is False and 'не поднялся' in res['error'] and 'тишина' in res['error']


# ————— down —————

def test_down_kills_only_own_marker_and_clears_state(tmp_path, monkeypatch):
    """На порту наш раздат — убит SIGTERM'ом, состояние снято; чужих не трогаем."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=8111, pid=333)
    killed = _patch_killers(monkeypatch, targets=[
        {'pid': 333, 'cmdline': f'{os.sys.executable} -m net_.net_serve serve /x'},
        {'pid': 444, 'cmdline': 'nginx: master process'}])

    res = net_serve_down(str(tmp_path))
    assert res['ok'] is True and res['killed'] == [333] and killed == [333]
    assert not _state_path(tmp_path, str(tmp_path)).exists()


def test_down_leaves_foreign_service_alone(tmp_path, monkeypatch):
    """На порту только чужая служба — down бессильно и безопасно: ноль сигналов."""
    _to_tmp(monkeypatch, tmp_path)
    killed = _patch_killers(monkeypatch, targets=[{'pid': 444, 'cmdline': 'nginx'}])

    res = net_serve_down(port=8111)
    assert res['ok'] is False and killed == [] and 'нет нашего раздата' in res['error']


def test_down_without_directory_and_port_refuses(tmp_path, monkeypatch):
    """Неизвестно, какой порт гасить — отказ, а не выстрел вслепую."""
    _to_tmp(monkeypatch, tmp_path)
    res = net_serve_down()
    assert res['ok'] is False and 'какой порт' in res['error']


def test_down_reports_process_that_did_not_die(tmp_path, monkeypatch):
    """Процесс не умер от сигнала — ok False со словами «процесс не умер»."""
    _to_tmp(monkeypatch, tmp_path)

    def kill(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(net_serve.os, 'kill', kill)
    monkeypatch.setattr(net_serve, 'proc_ps_kill',
                        lambda port: {'targets': [{'pid': 333, 'cmdline': 'net_.net_serve'}]})
    monkeypatch.setattr(net_serve, 'net_port_wait', lambda port, **kw: True)

    res = net_serve_down(port=8111)
    assert res['ok'] is False and res['killed'] == [] and res['error'] == 'процесс не умер'


# ————— status —————

def test_status_without_anything_known_is_dead(tmp_path):
    """Ни каталога, ни порта — мёртв и пусто, без единого вопроса к системе."""
    res = net_serve_status()
    assert res == {'ok': False, 'url': '', 'port': 0, 'alive': False}


def test_status_by_directory_reports_port_liveness(tmp_path, monkeypatch):
    """Статус по каталогу: url и alive из признака порта, ничего не меняется."""
    _to_tmp(monkeypatch, tmp_path)
    _write_state(tmp_path, str(tmp_path), port=8111, pid=333)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: False)
    res = net_serve_status(str(tmp_path))
    assert res == {'ok': True, 'url': 'http://127.0.0.1:8111', 'port': 8111, 'alive': True}

    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: True)
    assert net_serve_status(str(tmp_path))['alive'] is False


def test_status_by_port_ignores_state(tmp_path, monkeypatch):
    """Порт задан прямо — состояние каталога не спрашивается."""
    _to_tmp(monkeypatch, tmp_path)
    monkeypatch.setattr(net_serve, 'net_port_free', lambda port, **kw: True)
    res = net_serve_status(port=9000)
    assert res == {'ok': True, 'url': 'http://127.0.0.1:9000', 'port': 9000, 'alive': False}


# ————— подставные —————

class _Proc:
    """Ребёнок, который жив и молчит (poll — None)."""

    def poll(self):
        return None


def _boom_popen(*args, **kwargs):
    raise AssertionError('Popen не должен вызываться в этом сценарии')


def _to_tmp(monkeypatch, tmp_path):
    """Файлы состояния и лога — в tmp_path вместо /tmp."""
    monkeypatch.setattr(net_serve, 'NET_SERVE_STATE', str(tmp_path / 'net_serve-%s.json'))
    monkeypatch.setattr(net_serve, 'NET_SERVE_LOG', str(tmp_path / 'net_serve-%s.log'))


def _state_path(tmp_path, directory):
    return tmp_path / f"net_serve-{net_serve._net_serve_key(directory)}.json"


def _write_state(tmp_path, directory, port, pid):
    path = _state_path(tmp_path, directory)
    path.write_text(json.dumps({'pid': pid, 'port': port,
                                'directory': os.path.abspath(directory)}))


def _patch_killers(monkeypatch, targets):
    """Сигналы пишутся в список, порты «гасятся» мгновенно."""
    killed = []

    def kill(pid, sig):
        assert sig == 15
        killed.append(pid)

    monkeypatch.setattr(net_serve.os, 'kill', kill)
    monkeypatch.setattr(net_serve, 'proc_ps_kill', lambda port: {'targets': targets})
    monkeypatch.setattr(net_serve, 'net_port_wait', lambda port, **kw: True)
    return killed
