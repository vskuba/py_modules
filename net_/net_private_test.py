"""Тесты `net_private`: адрес внутренний или снаружи; цепочка X-Forwarded-For без публичных прыжков."""
import pytest

from net_.net_private import net_private_address, net_private_request


# ————— адрес —————

@pytest.mark.parametrize('address', [
    '127.0.0.1', '::1',                       # петли
    '10.1.2.3', '192.168.0.1', '172.16.5.5',  # частные сети RFC 1918
    '169.254.1.1', 'fe80::1',                  # link-local
    '::ffff:10.0.0.1',                         # v4, вписанный в v6
])
def test_inner_addresses_are_private(address):
    """Петля, частные и link-local — свои; включая v4-обёртку v6, которую кладёт прокси."""
    assert net_private_address(address) is True


@pytest.mark.parametrize('address', [
    '8.8.8.8', '1.1.1.1', '93.184.216.34',      # публичные
    '172.15.0.1',                              # на градус мимо частной /12
    '::ffff:8.8.8.8',                          # публичный v4 в v6-обёртке
])
def test_public_addresses_are_not_private(address):
    """Публичный адрес — False: решение по флагу сети, а не по «похоже на внутренний»."""
    assert net_private_address(address) is False


@pytest.mark.parametrize('junk', ['localhost', 'example.com', '', '   ', '999.1.1.1', '10.0.0'])
def test_non_addresses_are_not_private(junk):
    """Имя хоста и мусор — не адрес: False, а не исключение (ручка не должна осыпаться)."""
    assert net_private_address(junk) is False


def test_zones_and_spaces_do_not_hide_the_address():
    """Пробелы по краям и zone-id у link-local снимаются перед разбором."""
    assert net_private_address('  10.0.0.1  ') is True
    assert net_private_address('fe80::1%eth0') is True
    assert net_private_address('93.184.216.34%eth0') is False


# ————— запрос целиком —————

def test_request_from_loopback_without_proxy_is_inner():
    """Клиент с петли, прокси не было — запрос внутренний."""
    assert net_private_request('127.0.0.1') is True
    assert net_private_request('::1', forwarded_for='') is True


def test_request_proxy_chain_all_private_is_inner():
    """Прокси-цепочка из внутренних адресов — ничего снаружи не добавилось."""
    assert net_private_request('127.0.0.1', '10.0.0.2, 192.168.1.3 , ::1') is True


def test_request_one_public_hop_makes_it_outer():
    """Один публичный адрес в XFF — снаружи: прокси увидел настоящего клиента."""
    assert net_private_request('127.0.0.1', '93.184.216.34, 10.0.0.2') is False
    assert net_private_request('127.0.0.1', '10.0.0.2, 8.8.8.8') is False


def test_request_public_client_dominates_xff():
    """Сам клиент публичный — False, что бы ни лежало в заголовке."""
    assert net_private_request('93.184.216.34', '10.0.0.1') is False


def test_request_unparsable_hop_is_treated_as_outer():
    """Прыжок, не похожий на адрес («unknown», имя), — не «свой»: консервативно снаружи."""
    assert net_private_request('127.0.0.1', 'unknown') is False
    assert net_private_request('localhost', '') is False
