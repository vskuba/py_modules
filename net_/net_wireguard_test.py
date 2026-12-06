"""Тесты WireGuard-проброса: проверка конфига, сборка proxy-конфига и жизнь процесса.

Ни реального `wireproxy`, ни туннеля: `Popen`, свободный порт и ожидание порта
подставные, временные файлы переезжают в tmp_path.
"""
import os
import subprocess

import pytest

import net_.net_wireguard as wg


# ————— поднят ли системный интерфейс —————

def test_up_reads_sys_class_net(monkeypatch):
    """Ответ берётся из /sys/class/net/<iface>: есть каталог — поднят."""
    monkeypatch.setattr(wg, 'Path', _sysfs({'wg0'}))
    assert wg.net_wireguard_up('wg0') is True
    assert wg.net_wireguard_up('wg1') is False
    assert wg.net_wireguard_up() is True        # по умолчанию wg0


# ————— где бинарь —————

def test_bin_prefers_env_then_path_then_home(tmp_path, monkeypatch):
    """Порядок поиска: WIREPROXY_BIN, потом PATH, потом ~/go/bin; нет нигде — RuntimeError."""
    a = tmp_path / 'from-env'
    b = tmp_path / 'from-path'
    a.write_text('')
    b.write_text('')
    monkeypatch.setenv('WIREPROXY_BIN', str(a))
    monkeypatch.setattr(wg.shutil, 'which', lambda name: str(b))
    assert wg.net_wireguard_bin() == str(a)          # env важнее PATH

    monkeypatch.setenv('WIREPROXY_BIN', '')
    assert wg.net_wireguard_bin() == str(b)

    monkeypatch.setattr(wg.shutil, 'which', lambda name: None)
    go = tmp_path / 'go' / 'bin'
    go.mkdir(parents=True)
    home_bin = go / 'wireproxy'
    home_bin.write_text('')

    class _Home(type(wg.Path())):
        @classmethod
        def home(cls):
            return cls(str(tmp_path))

    monkeypatch.setattr(wg, 'Path', _Home)
    assert wg.net_wireguard_bin() == str(home_bin)

    monkeypatch.setenv('WIREPROXY_BIN', str(tmp_path / 'нет-такого'))
    with pytest.raises(RuntimeError, match='go install'):
        wg.net_wireguard_bin()


# ————— tcp-проброс —————

def test_tcp_writes_proxy_conf_and_yields_local_port(tmp_path, monkeypatch):
    """Счастливая дорога: конфиг собран, процесс запущен, порт дан; на выходе — terminate."""
    conf = tmp_path / 'peer.conf'
    conf.write_text('[Interface]\nPrivateKey = x\n')
    proc = _Popen([], events=[])
    made = _patch_tcp(monkeypatch, tmp_path, proc, port_up=True)

    with wg.net_wireguard_tcp(str(conf), 'db.example.com', 3306) as (host, port):
        assert (host, port) == ('127.0.0.1', 34567)
        body = open(made['proxy_conf'], encoding='utf-8').read()
        assert f'WGConfig = {conf}' in body
        assert 'BindAddress = 127.0.0.1:34567' in body
        assert 'Target = db.example.com:3306' in body

    assert proc.events == ['terminate', 'wait']       # живой ребёнок погашен мягко
    assert not os.path.exists(made['proxy_conf'])     # секретный temp снят
    assert made['popen_args'] == ['/bin/wp', '-s', '-c', made['proxy_conf']]


def test_tcp_failure_dumps_stderr_and_cleans_conf(tmp_path, monkeypatch):
    """Порт не занят — RuntimeError с хвостом stderr, процесс убит, temp снят."""
    conf = tmp_path / 'peer.conf'
    conf.write_text('[Interface]\n')
    proc = _Popen([], err='handshake failed: bad key')
    made = _patch_tcp(monkeypatch, tmp_path, proc, port_up=False)

    with pytest.raises(RuntimeError, match='не поднял.*handshake failed'):
        with wg.net_wireguard_tcp(str(conf), 'db.example.com', 3306):
            pass
    assert proc.events == ['kill'] and not os.path.exists(made['proxy_conf'])


def test_tcp_without_conf_refuses_before_any_process(tmp_path, monkeypatch):
    """Конфига нет — падаем до всякого запуска: ноль процессов, ноль temp-файлов."""
    calls = []
    monkeypatch.setattr(wg, '_free_port', lambda: calls.append(1) or 34567)

    with pytest.raises(RuntimeError, match='нет конфига WireGuard'):
        with wg.net_wireguard_tcp(str(tmp_path / 'нету.conf'), 'h', 1):
            pass
    assert calls == []


def test_tcp_already_dead_child_is_just_forgotten(tmp_path, monkeypatch):
    """Ребёнок умер сам (poll != None) — terminate не шлём, temp всё равно снимаем."""
    conf = tmp_path / 'peer.conf'
    conf.write_text('[Interface]\n')
    proc = _Popen([], code=1)                          # умер без сигнала
    made = _patch_tcp(monkeypatch, tmp_path, proc, port_up=True)

    with wg.net_wireguard_tcp(str(conf), 'h', 1) as got:
        assert got == ('127.0.0.1', 34567)
    assert proc.events == [] and not os.path.exists(made['proxy_conf'])


def test_tcp_stubborn_child_escalates_to_kill(tmp_path, monkeypatch):
    """Не встал за terminate+3 с — SIGKILL; временный конфиг всё равно снимается."""
    conf = tmp_path / 'peer.conf'
    conf.write_text('[Interface]\n')

    class Stubborn(_Popen):
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired('wireproxy', 3)

    proc = Stubborn([], events=[])
    made = _patch_tcp(monkeypatch, tmp_path, proc, port_up=True)

    with wg.net_wireguard_tcp(str(conf), 'h', 1):
        pass
    assert proc.events == ['terminate', 'kill'] and not os.path.exists(made['proxy_conf'])


# ————— подставные —————

class _Popen:
    """Процесс wireproxy: события сигналов в список, stderr по запросу."""

    def __init__(self, args, events=None, code=None, err=''):
        self.args = args
        self.events = events if events is not None else []
        self.code = code
        self.err = err

    def poll(self):
        return self.code

    def kill(self):
        self.events.append('kill')
        self.code = -9                                 # после SIGKILL процесс мёртв

    def terminate(self):
        self.events.append('terminate')

    def wait(self, timeout=None):
        self.events.append('wait')
        return 0

    def communicate(self, timeout=None):
        return '', self.err


def _sysfs(existing):
    """Подмена Path для `net_wireguard_up`: exists() — членство в set'е имён."""
    class _P:
        def __init__(self, *parts):
            self.name = parts[-1]

        def exists(self):
            return self.name in existing

    return _P


def _patch_tcp(monkeypatch, tmp_path, proc, port_up):
    """Вся внешность tcp — в tmp_path и подменные вызовы; возвращает журнал made."""
    made = {'proxy_conf': str(tmp_path / 'wireproxy-test.conf'),
            'popen_args': None}

    def popen(args, **kwargs):
        made['popen_args'] = args
        return proc

    def mkstemp(prefix='tmp', suffix=''):
        fd = os.open(made['proxy_conf'], os.O_CREAT | os.O_WRONLY, 0o600)
        return fd, made['proxy_conf']

    monkeypatch.setattr(wg, '_free_port', lambda: 34567)
    monkeypatch.setattr(wg, 'net_wireguard_bin', lambda: '/bin/wp')
    monkeypatch.setattr(wg, 'net_port_wait', lambda port, **kw: port_up)
    monkeypatch.setattr(wg.tempfile, 'mkstemp', mkstemp)
    monkeypatch.setattr(wg.subprocess, 'Popen', popen)
    return made
