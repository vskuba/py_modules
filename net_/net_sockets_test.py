"""Тесты «кто держит сокеты»: hex-адреса из /proc, строки ss, цепочки pid к контейнеру — без живой машины.

`ss`, `docker` и `/proc` подставные: разбираются образцы вывода, решается фильтрация
состояний, grep и порядок строк.
"""
import subprocess

import pytest

import net_.net_sockets as net_sockets
from net_.net_sockets import net_sockets_list


# ————— адреса из /proc/net/tcp —————

def test_hex_addr_v4_is_byte_reversed():
    """v4 в /proc лежит little-endian: октеты разворачиваются, порт — hex."""
    assert net_sockets._hex_addr('0100007F:1F90') == '127.0.0.1:8080'
    assert net_sockets._hex_addr('020011AC:0050') == '172.17.0.2:80'


def test_hex_addr_v4_in_v6_collapses_to_plain_v4():
    """Docker-мост (0:0:0:0:0:ffff:v4) сворачивается в v4 — таблица остаётся читаемой."""
    assert net_sockets._hex_addr('0000000000000000ffff0000010011ac:1F90') == '172.17.0.1:8080'


def test_hex_addr_real_v6_keeps_brackets():
    """Настоящий v6 — в скобках с нулями по канону; петля — тоже."""
    assert net_sockets._hex_addr('b80d0120000000000000000001000000:0016') == \
        '[2001:0db8:0000:0000:0000:0000:0000:0001]:22'
    assert net_sockets._hex_addr('00000000000000000000000001000000:0050') == \
        '[0000:0000:0000:0000:0000:0000:0000:0001]:80'


def test_hex_addr_unknown_length_is_honest():
    """Незнакомая длина — строка как есть: додумывать байты хуже, чем показать исходник."""
    assert net_sockets._hex_addr('abcd:0050') == 'abcd:80'


# ————— разбор строк ss и /proc —————

SS_OUTPUT = """State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
ESTAB  0      0      127.0.0.1:8080      127.0.0.1:54322  users:(("python3.12",pid=4242,fd=6))
LISTEN 0      4096   0.0.0.0:22          0.0.0.0:*
TIME-WAIT 0 0       [::1]:3000          [::1]:52000      users:(("chrome",pid=7,fd=8))
унансен-мусор
"""


def test_ss_host_skips_header_and_reads_pids(monkeypatch):
    """Заголовок и мусор мимо шаблона; pid берётся из users:(...), без него — 0."""
    monkeypatch.setattr(net_sockets.subprocess, 'run',
                        lambda *a, **kw: _Done(SS_OUTPUT))
    rows = net_sockets._ss_host()
    assert ('ESTAB', '127.0.0.1:8080', '127.0.0.1:54322', 4242) in rows
    assert ('LISTEN', '0.0.0.0:22', '0.0.0.0:*', 0) in rows
    assert ('TIME-WAIT', '[::1]:3000', '[::1]:52000', 7) in rows


def test_ss_host_names_the_missing_tool(monkeypatch):
    """`ss` не запустился — RuntimeError со словами про ss, а не молчаливая пустота."""
    def boom(*a, **kw):
        raise FileNotFoundError('no ss')

    monkeypatch.setattr(net_sockets.subprocess, 'run', boom)
    with pytest.raises(RuntimeError, match='ss'):
        net_sockets._ss_host()


def test_proc_net_skips_header_lines(monkeypatch):
    """Таблица /proc/net/tcp: заголовок и строки без известного st не становятся связями."""
    out = ('  sl  local_address rem_address   st tx_queue rx_queue tr tm->when ...\n'
           '   0: 0100007F:1F90 020011AC:0050 0A 00000000:00000000 00:00000000\n'
           '   1: 020011AC:C001 0A0A0A0A:01BB 01 00000000:00000000 00:00000000\n'
           '   2: aa bb cc ddee ff\n')
    monkeypatch.setattr(net_sockets.subprocess, 'run', lambda *a, **kw: _Done(out))
    assert net_sockets._proc_net('web') == [
        ('LISTEN', '127.0.0.1:8080', '172.17.0.2:80'),
        ('ESTAB', '172.17.0.2:49153', '10.10.10.10:443')]


def test_proc_net_docker_absent_is_empty(monkeypatch):
    """Контейнер испарился между `ps` и `exec` — пусто, без падения об OSError."""
    def boom(*a, **kw):
        raise FileNotFoundError('no docker')

    monkeypatch.setattr(net_sockets.subprocess, 'run', boom)
    assert net_sockets._proc_net('web') == []


# ————— pid → контейнер —————

def test_pid_container_walks_parents_to_init(monkeypatch):
    """Свой pid — имя сразу; чужой — цепочка родителей до init того же контейнера."""
    parents = {4242: 4241, 4241: 500, 500: 1}
    monkeypatch.setattr(net_sockets, '_ppid', lambda pid: parents.get(pid, 0))
    inits = {500: 'web'}
    assert net_sockets._pid_container(4242, inits) == 'web'
    assert net_sockets._pid_container(999, inits) == ''    # цепочка уходит к init хоста
    assert net_sockets._pid_container(0, inits) == ''      # pid не виден вовсе


def test_pid_container_stops_at_sixty_four_generations(monkeypatch):
    """Бесконечная цепочка (кольцо) не утаскивает в вечность: 64 шага и пусто."""
    monkeypatch.setattr(net_sockets, '_ppid', lambda pid: pid + 1)
    assert net_sockets._pid_container(1, {}) == ''


def test_container_inits_maps_pid_to_name(monkeypatch):
    """`docker inspect` — pid'ы init'ов; мусорные строки (не числа) пропускаются."""
    out = '101 /web\n202 /db\n— — \nне число /skip\n'
    monkeypatch.setattr(net_sockets, '_running', lambda: ['web', 'db'])
    monkeypatch.setattr(net_sockets.subprocess, 'run', lambda *a, **kw: _Done(out))
    assert net_sockets._container_inits() == {101: 'web', 202: 'db'}


def test_container_inits_silent_without_docker(monkeypatch):
    """Нет docker — просто пустая карта: хостовые строки всё равно нужны."""
    def boom(*a, **kw):
        raise OSError('no docker')

    monkeypatch.setattr(net_sockets.subprocess, 'run', boom)
    assert net_sockets._container_inits() == {}


# ————— список целиком: фильтр, grep, порядок —————

def test_list_drops_listen_and_time_wait_by_default(monkeypatch):
    """По умолчанию — живые соединения: LISTEN и TIME-WAIT отсечены, остальные живы."""
    _patch_sources(monkeypatch)
    rows = net_sockets_list()
    states = {r['state'] for r in rows}
    assert states == {'ESTAB', 'CLOSE-WAIT'}
    for row in rows:
        assert row['state'] in net_sockets.NET_SOCKETS_ALIVE


def test_list_all_states_keeps_the_whole_table(monkeypatch):
    """all_states=True — как `ss -a`: и LISTEN, и TIME-WAIT на месте."""
    _patch_sources(monkeypatch)
    rows = net_sockets_list(all_states=True)
    assert {r['state'] for r in rows} == {'ESTAB', 'LISTEN', 'TIME-WAIT', 'CLOSE-WAIT'}


def test_list_grep_filters_across_all_fields(monkeypatch):
    """grep ищет по любой колонке: порт соседа, имя контейнера, pid."""
    _patch_sources(monkeypatch)
    assert all('443' in ' '.join(str(v) for v in r.values())
               for r in net_sockets_list(grep='443'))
    assert len(net_sockets_list(grep='443')) == 2       # ESTAB к :443 с хоста и из c1
    assert net_sockets_list(grep='c1') == [r for r in net_sockets_list() if r['container'] == 'c1']


def test_list_rows_sorted_by_container_state_peer(monkeypatch):
    """Порядок строк детерминированный: контейнер, затем состояние, затем сосед."""
    _patch_sources(monkeypatch)
    rows = net_sockets_list(all_states=True)
    keys = [(r['container'], r['state'], r['peer']) for r in rows]
    assert keys == sorted(keys)


def test_list_host_row_carries_command_of_its_pid(monkeypatch):
    """Хостовый pid обставляется именем процесса; у чужого (pid 0) — пусто."""
    _patch_sources(monkeypatch)
    rows = net_sockets_list()
    estab = [r for r in rows if r['state'] == 'ESTAB' and not r['container']][0]
    assert estab['command'] == 'python3.12' and estab['pid'] == 4242
    listen = [r for r in net_sockets_list(all_states=True) if r['state'] == 'LISTEN'][0]
    assert listen['command'] == '' and listen['pid'] == 0


# ————— подставные —————

class _Done:
    def __init__(self, stdout):
        self.stdout = stdout


def _patch_sources(monkeypatch):
    """Источники строк — таблицы: хост 4 строки, контейнер c1 — одна ESTAB к :443."""
    monkeypatch.setattr(net_sockets, '_container_inits', lambda: {})
    monkeypatch.setattr(net_sockets, '_ss_host', lambda: [
        ('ESTAB', '127.0.0.1:8080', '93.184.216.34:443', 4242),
        ('ESTAB', '127.0.0.1:8080', '10.0.0.9:5000', 4242),
        ('LISTEN', '0.0.0.0:22', '0.0.0.0:*', 0),
        ('TIME-WAIT', '[::1]:3000', '[::1]:52000', 0),
        ('CLOSE-WAIT', '172.17.0.2:9', '8.8.8.8:53', 500)])
    monkeypatch.setattr(net_sockets, '_running', lambda: ['c1'])
    monkeypatch.setattr(net_sockets, '_proc_net',
                        lambda name: [('ESTAB', '172.17.0.2:44444', '93.184.216.34:443')])
    monkeypatch.setattr(net_sockets, '_command', lambda pid: 'python3.12' if pid else '')
