"""Тесты tests_net: решение «можно ли наружу» и заглушка connect — без сети.

Ни одного настоящего соединения: там, где страж должен пропустить адрес,
настоящий connect подменяется наблюдателем до установки стража — проверяется
только передача, а не сеть.
"""
import socket

import pytest

import tests_.tests_net as net
from tests_.tests_net import TESTS_NET_PORTS


# ————— решение —————


def test_allowed_service_ports_on_any_host():
    """Порты сервисов из константы разрешены на любом хосте: база и кэш свои."""
    assert set(TESTS_NET_PORTS) == {3306, 6379}
    assert net.tests_net_allowed(('db.internal', 3306)) is True
    assert net.tests_net_allowed(('10.20.0.5', 6379)) is True
    assert net.tests_net_allowed(('db.internal', 3307)) is False  # соседний порт уже чужой


def test_allowed_extra_ports_from_caller():
    """Служебный порт сьюта передают аргументом ports — он свой на любом хосте."""
    assert net.tests_net_allowed(('api.host', 8090), ports=(8090,)) is True
    assert net.tests_net_allowed(('api.host', 8091), ports=(8090,)) is False


def test_allowed_exact_pairs_only():
    """Пара из pairs — точная: тот же порт на чужом хосте — уже запрещено."""
    assert net.tests_net_allowed(('127.0.0.1', 8000), pairs=(('127.0.0.1', 8000),)) is True
    assert net.tests_net_allowed(('evil.example', 8000), pairs=(('127.0.0.1', 8000),)) is False


def test_allowed_foreign_port_denied_by_default():
    """Чужой порт без оговорок — запрещено: так док-страницы не утекут в интернет."""
    assert net.tests_net_allowed(('example.com', 443)) is False


def test_allowed_passes_through_non_inet_addresses():
    """unix-сокет — строка или кортеж из одного поля: не адрес сети, не трогать."""
    assert net.tests_net_allowed('/run/worker.sock') is True
    assert net.tests_net_allowed(('/tmp/s',)) is True


def test_allowed_coerces_string_port():
    """Порт из env приходит строкой — сравнение всё равно по числу."""
    assert net.tests_net_allowed(('db.internal', '3306')) is True


# ————— заглушка connect —————


def test_guard_blocks_foreign_address(monkeypatch):
    """Чужий адрес поднимает AssertionError с адресом — наружу сьют не выйдет."""
    net.tests_net_guard(monkeypatch, what='some_test')

    with socket.socket() as sock:
        with pytest.raises(AssertionError) as err:
            sock.connect(('93.184.216.34', 443))

    assert 'some_test' in str(err.value)
    assert '93.184.216.34' in str(err.value)


def test_guard_names_hint_when_given(monkeypatch):
    """Подсказка из hint попадает в текст — красная сьют сама говорит, что делать."""
    net.tests_net_guard(monkeypatch, what='chat_test', hint='оберни в http_mock')

    with socket.socket() as sock:
        with pytest.raises(AssertionError) as err:
            sock.connect_ex(('8.8.8.8', 53))

    assert 'оберни в http_mock' in str(err.value)


def test_guard_default_message_points_to_stub(monkeypatch):
    """Без hint текст отсылает к заглушке — сьют не гадает, а идёт смотреть её."""
    net.tests_net_guard(monkeypatch, what='plain_test')

    with socket.socket() as sock:
        with pytest.raises(AssertionError) as err:
            sock.connect(('example.com', 443))

    assert 'заглушк' in str(err.value)


def test_guard_forwards_allowed_addresses(monkeypatch):
    """Разрешенный адрес доходит до настоящего connect — страж его не глотает."""
    seen: list = []
    monkeypatch.setattr(socket.socket, 'connect', lambda self, address: seen.append(address))
    net.tests_net_guard(monkeypatch, ports=(7777,), pairs=(('127.0.0.1', 8000),))

    with socket.socket() as sock:
        sock.connect(('some.host', 7777))   # порт из ports — пропущен
        sock.connect(('127.0.0.1', 8000))   # точная пара — пропущена

    assert seen == [('some.host', 7777), ('127.0.0.1', 8000)]


def test_guard_default_ports_pass_and_rest_raise(monkeypatch):
    """Без args: mysql/redis-порты проходят на любом хосте, остальное — стена."""
    seen: list = []
    monkeypatch.setattr(socket.socket, 'connect', lambda self, address: seen.append(address))
    net.tests_net_guard(monkeypatch, what='default_ports')

    with socket.socket() as sock:
        sock.connect(('db.container', 3306))
        with pytest.raises(AssertionError):
            sock.connect(('db.container', 3307))

    assert seen == [('db.container', 3306)]


def test_guard_forwards_allowed_to_connect_ex(monkeypatch):
    """connect_ex — тоже точка выхода: разрешенный адрес возвращается заглушке."""
    seen: list = []
    monkeypatch.setattr(socket.socket, 'connect_ex',
                        lambda self, address: (seen.append(address), 0)[1])
    net.tests_net_guard(monkeypatch, ports=(6379,))

    with socket.socket() as sock:
        assert sock.connect_ex(('cache.internal', 6379)) == 0
        with pytest.raises(AssertionError):
            sock.connect_ex(('cache.internal', 6380))

    assert seen == [('cache.internal', 6379)]
