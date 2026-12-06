"""Тесты пробы поддоменов: live vs wildcard-фантом решают адреса, не факт записи; DoH подставной."""
import httpx

import net_.net_sub as net_sub
from net_.net_sub import net_sub_probe


# ————— A-запись одного имени —————

def test_a_answers_only_addresses_skipping_cname_and_empty(monkeypatch):
    """Из ответа DoH берутся только type=1 с непустым data: CNAME — не адрес."""
    def fake_get(url, params=None, timeout=None):
        return _Resp({'Answer': [{'type': 5, 'data': 'gap.hoster.net.'},
                                 {'type': 1, 'data': '1.2.3.4'},
                                 {'type': 1, 'data': ''}]})

    monkeypatch.setattr(net_sub.httpx, 'get', fake_get)
    assert net_sub._net_sub_a('dev.example.com', 8.0) == ['1.2.3.4']


def test_a_failure_reads_as_no_address(monkeypatch):
    """Отказ DoH — пустой список: домен молчит, перепись идёт дальше."""
    def boom(*a, **kw):
        raise httpx.ConnectError('down')

    monkeypatch.setattr(net_sub.httpx, 'get', boom)
    assert net_sub._net_sub_a('dev.example.com', 8.0) == []


# ————— вердикт по домену —————

def test_wildcard_zone_reports_no_live_hosts(monkeypatch):
    """Зона с wildcard: все пробы = адрес apex → wildcard True, живых нет, ok False."""
    table = {'example.com': ['1.1.1.1']} | {f'{w}.example.com': ['1.1.1.1']
                                            for w in ('dev', 'test', 'shop', 'm')}
    [row] = _probe(monkeypatch, table)['rows']
    assert row['wildcard'] is True
    assert sorted(row['phantom']) == sorted(f'{w}.example.com' for w in ('dev', 'test', 'shop', 'm'))
    assert row['live'] == []


def test_live_on_foreign_ip_inside_wildcard_zone(monkeypatch):
    """Живой поддомен поверх дикой зоны: адрес не apex → в live, фантом виден рядом."""
    table = {'example.com': ['1.1.1.1'],
             'dev.example.com': ['1.1.1.1'],           # фантом дикой зоны
             'shop.example.com': ['5.6.7.8'],          # настоящая машина
             'test.example.com': [], 'm.example.com': []}
    res = _probe(monkeypatch, table)
    [row] = res['rows']
    assert row['live'] == [{'sub': 'shop.example.com', 'a': ['5.6.7.8']}]
    assert row['phantom'] == ['dev.example.com']
    assert res['ok'] is True


def test_partial_phantoms_below_threshold_are_not_wildcard(monkeypatch):
    """Один фантом из четырёх — рано кричать «wildcard»: ниже порога двух третей проб."""
    table = {'example.com': ['1.1.1.1'], 'dev.example.com': ['1.1.1.1'],
             'test.example.com': [], 'shop.example.com': [], 'm.example.com': []}
    [row] = _probe(monkeypatch, table)['rows']
    assert row['wildcard'] is False and row['phantom'] == ['dev.example.com']


def test_dead_apex_pushes_resolved_sub_into_live(monkeypatch):
    """Apex без адреса, поддомен резолвится — сравнить не с чем, проба идёт в live."""
    table = {'example.com': [], 'dev.example.com': ['2.2.2.2'],
             'test.example.com': [], 'shop.example.com': [], 'm.example.com': []}
    [row] = _probe(monkeypatch, table)['rows']
    assert row['live'] == [{'sub': 'dev.example.com', 'a': ['2.2.2.2']}]
    assert row['wildcard'] is False and row['apex'] == []


def test_superset_of_apex_ips_is_live(monkeypatch):
    """Поддомен смотрит на apex-адрес плюс чужой — это уже не чистый фантом."""
    table = {'example.com': ['1.1.1.1'], 'dev.example.com': ['1.1.1.1', '9.9.9.9'],
             'test.example.com': [], 'shop.example.com': [], 'm.example.com': []}
    [row] = _probe(monkeypatch, table)['rows']
    assert [live['sub'] for live in row['live']] == ['dev.example.com']
    assert row['phantom'] == []


def test_several_domains_come_as_rows_in_order(monkeypatch):
    """Несколько доменов — строки в том же порядке, ok по любому живому в веере."""
    table = {'a.com': ['1.1.1.1'], 'dev.a.com': ['2.2.2.2'],      # живой на чужом IP
             'b.com': ['3.3.3.3'], 'dev.b.com': ['3.3.3.3']}      # фантом
    monkeypatch.setattr(net_sub, '_net_sub_a', _answers(table))
    res = net_sub_probe(['a.com', 'b.com'], words=('dev',), workers=4)

    assert [r['domain'] for r in res['rows']] == ['a.com', 'b.com']
    assert res['rows'][0]['live'] and not res['rows'][1]['live']
    assert res['ok'] is True


# ————— подставные —————

class _Resp:
    """Ответ DoH: только json()."""

    def __init__(self, js):
        self._js = js

    def json(self):
        return self._js


def _answers(table):
    """`_net_sub_a` по таблице «имя → адреса»; чего нет — пусто."""
    def a(name, timeout):
        return list(table.get(name, []))
    return a


def _probe(monkeypatch, table, words=('dev', 'test', 'shop', 'm')):
    """Проба example.com с подменой резолвера."""
    monkeypatch.setattr(net_sub, '_net_sub_a', _answers(table))
    return net_sub_probe(['example.com'], words=words, workers=4)
