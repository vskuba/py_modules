"""Тесты `net_port`: free — попытка подключения, wait — решение по признаку. Сокеты подставные."""
import socket

import net_.net_port as net_port
from net_.net_port import net_port_free, net_port_wait


# ————— free: занят ли порт —————

def test_free_says_busy_when_someone_accepted(monkeypatch):
    """Соединение принято — порт занят: ответ False, и окно попытки отдано create_connection."""
    seen = {}

    def create(addr, timeout=None):
        seen['addr'], seen['timeout'] = addr, timeout
        return _Conn()

    monkeypatch.setattr(net_port.socket, 'create_connection', create)
    assert net_port_free(8123, host='0.0.0.0', timeout=0.5) is False
    assert seen == {'addr': ('0.0.0.0', 8123), 'timeout': 0.5}


def test_free_says_free_when_refused(monkeypatch):
    """Отказ в соединении — свободен: True (главный бытовой случай — ConnectionRefused)."""
    def create(addr, timeout=None):
        raise ConnectionRefusedError(111, 'Connection refused')

    monkeypatch.setattr(net_port.socket, 'create_connection', create)
    assert net_port_free(8123) is True


def test_free_timeout_counts_as_free(monkeypatch):
    """Таймаут попытки — тоже OSError: порт считаем свободным, а не «не знаю»."""
    def create(addr, timeout=None):
        raise socket.timeout('timed out')

    monkeypatch.setattr(net_port.socket, 'create_connection', create)
    assert net_port_free(8123) is True


# ————— wait: дождаться нужного признака —————

def test_wait_up_returns_when_port_became_busy(monkeypatch):
    """up=True: порт занялся на третьей попытке — дождались, между попытками спали step."""
    clock = _Clock()
    monkeypatch.setattr(net_port, 'net_port_free', _free_seq([True, True, False]))
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(8123, up=True, timeout=10, step=0.25) is True
    assert clock.slept == [0.25, 0.25]


def test_wait_up_already_busy_returns_without_sleep(monkeypatch):
    """Порт занят с самого начала — None лишних пауз: первый же опрос решает."""
    clock = _Clock()
    monkeypatch.setattr(net_port, 'net_port_free', _free_seq([False]))
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(8123, up=True, timeout=10, step=0.25) is True
    assert clock.slept == []


def test_wait_down_returns_when_port_released(monkeypatch):
    """up=False: ждём освобождения — занят, потом свободен — дождались."""
    clock = _Clock()
    monkeypatch.setattr(net_port, 'net_port_free', _free_seq([False, True]))
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(8123, up=False, timeout=10, step=0.5) is True
    assert clock.slept == [0.5]


def test_wait_gives_up_flag_not_exception(monkeypatch):
    """Не дождались — это False, а не исключение; цикл ровно до дедлайна."""
    clock = _Clock()
    monkeypatch.setattr(net_port, 'net_port_free', _free_seq([True]))
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(8123, up=True, timeout=1.0, step=0.25) is False
    assert clock.slept == [0.25] * 4        # 0, .25, .5, .75 — на t=1.0 дедлайн


def test_wait_clamps_last_sleep_to_deadline(monkeypatch):
    """Step больше остатка времени — спим ровно до дедлайна, не перебирая срок."""
    clock = _Clock()
    monkeypatch.setattr(net_port, 'net_port_free', _free_seq([True]))
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(8123, up=True, timeout=0.3, step=5.0) is False
    assert clock.slept == [0.3]


def test_wait_passes_port_and_host_to_probe(monkeypatch):
    """Опрос идёт на тот же порт и хост, что просили, — на подсети смотрим оттуда."""
    clock = _Clock()
    calls = []

    def free(port, host='127.0.0.1'):
        calls.append((port, host))
        return False

    monkeypatch.setattr(net_port, 'net_port_free', free)
    _patch_clock(monkeypatch, clock)

    assert net_port_wait(9999, up=True, host='10.0.0.1', timeout=1, step=0.1) is True
    assert calls == [(9999, '10.0.0.1')]


# ————— подставные —————

class _Conn:
    """Принятое соединение: контекст-менеджер без содержимого."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Clock:
    """Фальшивое время: sleep двигает стрелку, записи пауз видны тесту."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _patch_clock(monkeypatch, clock):
    monkeypatch.setattr(net_port.time, 'monotonic', clock.monotonic)
    monkeypatch.setattr(net_port.time, 'sleep', clock.sleep)


def _free_seq(seq):
    """net_port_free по кругу из seq: последняя запись повторяется вечно."""
    state = {'i': 0}

    def free(port, host='127.0.0.1'):
        value = seq[min(state['i'], len(seq) - 1)]
        state['i'] += 1
        return value

    return free
