"""Тесты PTR-переписи: arpa-имена, разворот CIDR в список адресов, пулы имён — DoH подставной."""
import httpx

import net_.net_ptr as net_ptr
from net_.net_ptr import net_ptr_get, net_ptr_sweep


# ————— arpa-имена для реверса —————

def test_arpa_v4_reverses_octets():
    """v4: октеты задом наперёд + in-addr.arpa — как требует RFC 1035."""
    assert net_ptr._net_ptr_arpa('1.23.45.6') == '6.45.23.1.in-addr.arpa'
    assert net_ptr._net_ptr_arpa('8.8.8.8') == '8.8.8.8.in-addr.arpa'


def test_arpa_v6_reverses_nibbles():
    """v6: 32 ниббла реверсом + ip6.arpa — сверяем с канонической формой адреса."""
    nibbles = list('20010db8' + '0' * 20 + '0001')          # 2001:db8::1 целиком
    assert len(nibbles) == 32
    expected = '.'.join(reversed(nibbles)) + '.ip6.arpa'
    assert net_ptr._net_ptr_arpa('2001:db8::1') == expected


# ————— разворот адресов и CIDR —————

def test_expand_dedups_plain_addresses_keeps_order():
    """Голые адреса: порядок targets, повторы и пустые строки — вне списка."""
    assert net_ptr._net_ptr_expand(['1.1.1.1', '', '2.2.2.2', '1.1.1.1'], 4096) == \
        ['1.1.1.1', '2.2.2.2']
    assert net_ptr._net_ptr_expand('9.9.9.9', 4096) == ['9.9.9.9']      # строка тоже принимается


def test_expand_cidr_yields_hosts_and_normalizes_host_bits():
    """CIDR: только хосты; ненулевые хост-биты не ломают — сеть нормализуется."""
    assert net_ptr._net_ptr_expand(['192.168.0.0/30'], 4096) == \
        ['192.168.0.1', '192.168.0.2']
    assert net_ptr._net_ptr_expand(['10.0.0.5/30'], 4096) == ['10.0.0.5', '10.0.0.6']


def test_expand_v6_and_overlap_between_entries():
    """v6-квартал — хосты квартала; пересечение CIDR и голого адреса — без дублей."""
    got = net_ptr._net_ptr_expand(['2001:db8::/126'], 4096)
    assert set(got) == {'2001:db8::1', '2001:db8::2', '2001:db8::3'}
    assert net_ptr._net_ptr_expand(['10.0.0.0/30', '10.0.0.1'], 4096) == \
        ['10.0.0.1', '10.0.0.2']


def test_expand_cap_limits_a_cidr():
    """cap — потолок с одного CIDR: палец в /8 не должен раздувать перепись."""
    got = net_ptr._net_ptr_expand(['10.0.0.0/24'], cap=3)
    assert got == ['10.0.0.1', '10.0.0.2', '10.0.0.3']


# ————— один PTR через DoH —————

def test_get_asks_ptr_by_arpa_and_strips_trailing_dot(monkeypatch):
    """Запрос летит на dns.google с arpa-именем; хвостовая точка ответа снята."""
    seen = {}

    def fake_get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return _Resp({'Answer': [{'data': 'vm12.hoster.example.com.'}]})

    monkeypatch.setattr(net_ptr.httpx, 'get', fake_get)
    assert net_ptr_get('1.23.45.6') == 'vm12.hoster.example.com'
    assert seen['url'] == net_ptr.DOH
    assert seen['params'] == {'name': '6.45.23.1.in-addr.arpa', 'type': 'PTR'}


def test_get_empty_answer_means_no_reverse(monkeypatch):
    """Ни Answer, ни Value — пустая строка: «реверса нет», а не ошибка."""
    monkeypatch.setattr(net_ptr.httpx, 'get', lambda *a, **kw: _Resp({'Status': 3}))
    assert net_ptr_get('8.8.8.8') == ''


def test_get_network_failure_silences_to_empty(monkeypatch):
    """DoH лег в отказ — та же пустая строка: перепись от одной потери не роняется."""
    def boom(*a, **kw):
        raise httpx.ConnectError('down')

    monkeypatch.setattr(net_ptr.httpx, 'get', boom)
    assert net_ptr_get('8.8.8.8') == ''


# ————— перепись пачкой —————

def test_sweep_groups_names_into_pools_biggest_first(monkeypatch):
    """by_name — pools по убыванию; map хранит порядок адресов; счётчики сходятся."""
    table = {'185.104.45.1': 'a.hoster.net', '185.104.45.2': 'a.hoster.net',
             '185.104.45.3': 'b.hoster.net', '185.104.45.4': '',
             '185.104.45.5': '', '185.104.45.6': 'b.hoster.net'}
    monkeypatch.setattr(net_ptr, '_net_ptr_answer',
                        lambda name, timeout: table[_first(name)])

    res = net_ptr_sweep(['185.104.45.0/29', '185.104.45.1'], workers=4)
    assert res['probed'] == 6 and res['named'] == 4       # .1 повтор из второго targets не сдвоился
    assert res['ok'] is True
    assert list(res['map'])[:3] == ['185.104.45.1', '185.104.45.2', '185.104.45.3']
    assert list(res['by_name']) == ['a.hoster.net', 'b.hoster.net', '']  # пулы по убыванию
    assert res['by_name']['a.hoster.net'] == ['185.104.45.1', '185.104.45.2']


def test_sweep_all_unnamed_is_not_ok(monkeypatch):
    """Квартал без единого реверса — ok False: пустая перепись названа пустой."""
    monkeypatch.setattr(net_ptr, '_net_ptr_answer', lambda name, timeout: '')
    res = net_ptr_sweep('185.104.45.0/29', workers=4)
    assert res['ok'] is False and res['named'] == 0 and res['probed'] == 6


# ————— подставные —————

class _Resp:
    """Ответ DoH: только json()."""

    def __init__(self, js):
        self._js = js

    def json(self):
        return self._js


def _first(arpa_name: str) -> str:
    """Из arpa-имени обратно к адресу — по таблице PTR без живого DNS."""
    head = arpa_name.removesuffix('.in-addr.arpa')
    if head == arpa_name:                                # v6 сюда не доходит, но честно
        return arpa_name
    return '.'.join(head.split('.')[::-1])
