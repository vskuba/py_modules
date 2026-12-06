"""Тесты `net_who`: DoH-записи, dig к NS, RDAP/whois-реестры и сводная таблица.

Сеть выключена совсем: `httpx.AsyncClient`, `subprocess.run`, whois-сокет и
`asyncio.sleep` подставные; проверяется разбор ответов и решение слоя.
"""
import asyncio
import json
import subprocess

import httpx
import pytest

import net_.net_who as who


# ————— DNS через DoH —————

def test_dns_returns_raw_records_per_type(monkeypatch):
    """Answer отдаётся как есть, тип за типом; где ответа нет — пустой список."""
    def script(url, params):
        t = params['type']
        if t == 'A':
            return {'Answer': [{'type': 1, 'data': '93.184.216.34'}]}
        if t == 'NS':
            return {'Answer': [{'type': 2, 'data': 'ns1.example.com.'},
                               {'type': 2, 'data': 'ns2.example.com.'}]}
        return {'Status': 3}                                       # NXDOMAIN: Answer нет вовсе

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))
    res = asyncio.run(who.net_who_dns('example.com', ('A', 'NS', 'TXT')))
    assert res['ok'] is True and res['domain'] == 'example.com'
    assert res['records']['A'] == ['93.184.216.34']
    assert res['records']['NS'] == ['ns1.example.com.', 'ns2.example.com.']  # точка сырая
    assert res['records']['TXT'] == []


def test_dns_one_type_down_does_not_sink_the_rest(monkeypatch):
    """Отказ по одному типу — [] по нему; остальные домены живые — ok True."""
    def script(url, params):
        if params['type'] == 'AAAA':
            raise httpx.ConnectError('dns down')
        return {'Answer': [{'data': 'ns1.example.com.'}]}

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))
    res = asyncio.run(who.net_who_dns('example.com', ('AAAA', 'NS')))
    assert res['records'] == {'AAAA': [], 'NS': ['ns1.example.com.']}
    assert res['ok'] is True


def test_dns_all_empty_is_not_ok(monkeypatch):
    """Ни одной записи — ok False: «домен пуст» различимо от «домен жив»."""
    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(lambda url, params: {}))
    assert asyncio.run(who.net_who_dns('нет.такого'))['ok'] is False


# ————— dig прямо к NS —————

DIG_A = """; <<>> DiG 9.18 <<>> +noall +comments +answer example.com A @ns1
;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 42
;; flags: qr aa rd; QUERY: 1, ANSWER: 2, AUTHORITY: 0, ADDITIONAL: 1

;example.com.             IN      A
example.com.      300     IN      A       93.184.216.34
example.com.      300     IN      A       93.184.216.99
"""

DIG_NOAA = DIG_A.replace('flags: qr aa rd', 'flags: qr rd')


def test_dig_reads_answers_and_aa_flag(monkeypatch):
    """Комментарии (строки с ';') мимо, ответ — последнее поле; флаг aa из заголовка."""
    seen = {}

    def run(cmd, **kw):
        seen['cmd'] = cmd
        return _Done(DIG_A)

    monkeypatch.setattr(who.subprocess, 'run', run)
    assert who._net_who_dig('ns1.example.com', 'example.com', 'A') == \
        {'aa': True, 'values': ['93.184.216.34', '93.184.216.99'], 'error': ''}
    assert seen['cmd'][-3:] == ['@ns1.example.com', 'example.com', 'A']


def test_dig_soa_serial_is_seventh_field_cname_loses_dot(monkeypatch):
    """У SOA берём серийник (7-е поле), у CNAME — значение без хвостовой точки."""
    soa = ('example.com. 3600 IN SOA ns1.example.org. hostmaster.example.org. '
           '2026071401 7200 3600 1209600 3600\n')
    monkeypatch.setattr(who.subprocess, 'run', lambda *a, **kw: _Done(soa))
    assert who._net_who_dig('ns1', 'example.com', 'SOA')['values'] == ['2026071401']

    cname = 'example.com. 300 IN CNAME target.example.org.\n'
    monkeypatch.setattr(who.subprocess, 'run', lambda *a, **kw: _Done(cname))
    assert who._net_who_dig('ns1', 'example.com', 'CNAME')['values'] == ['target.example.org']


def test_dig_errors_come_back_as_words(monkeypatch):
    """Таймаут и отсутствие binary — строка ошибки вместо исключения: NS-опрос не роняет веер."""
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired('dig', 20)

    monkeypatch.setattr(who.subprocess, 'run', timeout)
    assert who._net_who_dig('ns1', 'example.com', 'A') == \
        {'aa': False, 'values': [], 'error': 'timeout'}

    def missing(*a, **kw):
        raise FileNotFoundError('no dig')

    monkeypatch.setattr(who.subprocess, 'run', missing)
    assert who._net_who_dig('ns1', 'example.com', 'A')['error'] == 'FileNotFoundError'


# ————— сверка авторитетных NS с рекурсивным —————

def test_aa_compares_authors_with_recursive_and_spots_drift(monkeypatch):
    """aa+serial сваливаются по серверам; diff — когда A автора не совпал с общим DNS."""
    _patch_aa(monkeypatch, ns=['ns1.example.com'], rec_a=['93.184.216.34'],
              dig_a=['93.184.216.34'])
    res = asyncio.run(who.net_who_aa('example.com'))
    assert res['ok'] is True and res['diff'] is False and res['error'] == ''
    assert res['servers']['ns1.example.com'] == \
        {'aa': True, 'soa': '2026071401', 'error': '', 'A': ['93.184.216.34'], 'AAAA': []}
    assert res['recursive'] == {'A': ['93.184.216.34'], 'AAAA': []}

    _patch_aa(monkeypatch, ns=['ns1.example.com'], rec_a=['93.184.216.34'],
              dig_a=['5.5.5.5'])
    assert asyncio.run(who.net_who_aa('example.com'))['diff'] is True


def test_aa_without_ns_is_not_ok(monkeypatch):
    """NS пустые — спросить некого: ok False с внятной причиной."""
    _patch_aa(monkeypatch, ns=[], rec_a=[], dig_a=[])
    res = asyncio.run(who.net_who_aa('example.com'))
    assert res['ok'] is False and 'NS пусты' in res['error']


def test_aa_without_dig_says_path(monkeypatch):
    """Нет dig в PATH — ошибка словами, и DNS даже не спрашивается."""
    monkeypatch.setattr(who.shutil, 'which', lambda name: None)
    called = []

    async def dns(domain, types):
        called.append(domain)
        return {'ok': True, 'domain': domain, 'records': {}}

    monkeypatch.setattr(who, 'net_who_dns', dns)
    res = asyncio.run(who.net_who_aa('example.com'))
    assert res['ok'] is False and res['error'] == 'в PATH нет dig' and called == []


def test_aa_explicit_servers_skip_the_ns_lookup(monkeypatch):
    """Серверы заданы руками — их и спрашиваем, NS из DNS не нужны."""
    asked = []

    def dig(server, target, rtype):
        asked.append(server)
        return {'aa': False, 'values': [], 'error': 'timeout' if rtype == 'A' else ''}

    _patch_aa(monkeypatch, ns=[], rec_a=[], dig_a=[], dig=dig)
    res = asyncio.run(who.net_who_aa('example.com', servers=['ns9.other.net']))
    assert res['ok'] is True                          # ответ есть, пусть и с ошибкой
    assert res['servers']['ns9.other.net']['error'] == 'timeout'
    assert set(asked) == {'ns9.other.net'}


# ————— RDAP: владелец IP и даты домена —————

RDAP_IP = {'name': 'NET-ONE', 'startAddress': '185.104.45.0',
           'endAddress': '185.104.45.255', 'country': 'nl', 'entities': [
               {'roles': ['owner'], 'vcardArray': ['vcard', [
                   ['kind', {}, 'text', 'org'], ['fn', {}, 'text', 'HOSER BV']]]},
               {'roles': ['abuse'], 'vcardArray': ['vcard', [
                   ['kind', {}, 'text', 'group'], ['fn', {}, 'text', 'abuse desk'],
                   ['email', {}, 'text', 'abuse@hoser.example']]]}]}


def test_ip_owner_from_rdap_and_ripestast(monkeypatch):
    """ASN и держатель маршрута — из RIPEstat, остальное из RDAP; страна в верхний регистр."""
    def script(url, params):
        if 'rdap' in url:
            return RDAP_IP
        return {'data': {'asns': [{'asn': 202425, 'holder': 'HOSER BV'}]}}

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))
    res = asyncio.run(who.net_who_ip('185.104.45.7'))
    assert res['ok'] is True
    assert res['asn'] == '202425' and res['as_name'] == 'HOSER BV'
    assert res['org'] == 'HOSER BV' and res['abuse'] == 'abuse@hoser.example'
    assert res['net'] == 'NET-ONE' and res['range'] == '185.104.45.0 - 185.104.45.255'
    assert res['country'] == 'NL'


def test_ip_org_prefers_kind_org_over_maintainer_account(monkeypatch):
    """`fn` первой сущности — мейнтейнер-учётка (*-MNT): организацию ищем по kind/roles."""
    js = dict(RDAP_IP, entities=[{'roles': ['registrar'], 'vcardArray': ['vcard', [
                  ['kind', {}, 'text', 'individual'], ['fn', {}, 'text', 'HOSTINGUA-MNT']]]}])
    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(lambda url, params: js))
    assert asyncio.run(who.net_who_ip('185.104.45.7'))['org'] == 'NET-ONE'   # имя сети

    js['entities'] = [{'roles': ['registrant'], 'vcardArray': ['vcard',
                    [['kind', {}, 'text', 'individual'], ['fn', {}, 'text', 'Victor']]]}]
    assert asyncio.run(who.net_who_ip('185.104.45.7'))['org'] == 'Victor'


def test_ip_survives_ripestast_outage_keeps_rdap(monkeypatch):
    """RIPEstat лёг — ASN пустой, RDAP-часть всё равно полная: без ASN сеть полезна."""
    def script(url, params):
        if 'rdap' not in url:
            raise httpx.ConnectError('stat down')
        return RDAP_IP

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))
    res = asyncio.run(who.net_who_ip('185.104.45.7'))
    assert res['ok'] is True and res['asn'] == '' and res['org'] == 'HOSER BV'


def test_ip_rdap_down_reports_reason(monkeypatch):
    """RDAP лёг — ok False с причиной словами, а не половину полей наугад."""
    monkeypatch.setattr(who.httpx, 'AsyncClient',
                        _client(lambda url, params: httpx.ConnectError('rdap down')))
    res = asyncio.run(who.net_who_ip('185.104.45.7'))
    assert res['ok'] is False and 'rdap down' in res['error']


def test_json_retries_unparseable_and_raises_with_code(monkeypatch):
    """429/не-JSON повторяется трижды с паузами; не помогло — RuntimeError с кодом."""
    slept = []

    async def fast(seconds):
        slept.append(seconds)

    monkeypatch.setattr(who.asyncio, 'sleep', fast)
    hits = []

    def script(url, params):
        hits.append(url)
        return _Resp('', status_code=429, text='<html>rate limited</html>')

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))

    async def go():
        async with who.httpx.AsyncClient() as c:
            return await who._net_who_json(c, 'https://rdap.org/ip/1.2.3.4')

    with pytest.raises(RuntimeError, match='HTTP 429'):
        asyncio.run(go())
    assert len(hits) == 3 and slept == [1.5, 3.0]


def test_json_second_try_succeeds(monkeypatch):
    """Второй заход отдал JSON — повтор окупился, наружу чистый ответ."""
    async def no_sleep(seconds):
        pass

    monkeypatch.setattr(who.asyncio, 'sleep', no_sleep)
    hits = []

    def script(url, params):
        hits.append(url)
        return _Resp('', status_code=429) if len(hits) == 1 else {'x': 1}

    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(script))

    async def go():
        async with who.httpx.AsyncClient() as c:
            return await who._net_who_json(c, 'https://rdap.org/domain/x.test')

    assert asyncio.run(go()) == {'x': 1} and len(hits) == 2


# ————— вложенные сущности —————

def test_entities_flatten_parents_before_children():
    """vcard-карточки разворачиваются вглубь: родитель раньше abuse-ребёнка."""
    tree = [{'roles': ['registrar'], 'vcardArray': ['vcard', [
                ['fn', {}, 'text', 'REG LLC'], ['kind', {}, 'text', 'org'],
                ['заметка']]],                              # карточка без значения — мимо
            'entities': [{'roles': ['abuse'], 'vcardArray': ['vcard', [
                ['fn', {}, 'text', 'abuse desk'], ['email', {}, 'text', 'a@b.example']]]}]},
            {'roles': ['registrant'], 'vcardArray': ['vcard', [['fn', {}, 'text', 'V']]]}]
    assert who._net_who_entities(tree) == [
        (['registrar'], 'org', 'REG LLC', ''),
        (['abuse'], '', 'abuse desk', 'a@b.example'),
        (['registrant'], '', 'V', '')]
    assert who._net_who_entities(None) == []


# ————— даты регистрации: RDAP, а где молчит — whois-43 —————

def test_reg_from_rdap_events_and_registrar_vcard(monkeypatch):
    """RDAP живой: даты из events (до даты), регистратор из vcard с ролью registrar."""
    js = {'events': [{'eventAction': 'registration', 'eventDate': '2011-05-04T10:00:00Z'},
                     {'eventAction': 'expiration', 'eventDate': '2030-05-04T10:00:00Z'}],
          'entities': [{'roles': ['registrar'], 'vcardArray': ['vcard',
                        [['fn', {}, 'text', 'REG LLC']]]}]}
    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(lambda url, params: js))
    res = asyncio.run(who.net_who_reg('example.com'))
    assert res['ok'] is True and res['source'] == 'rdap'
    assert res['created'] == '2011-05-04' and res['expires'] == '2030-05-04'
    assert res['registrar'] == 'REG LLC'


def test_reg_falls_back_to_whois_with_iana_bootstrap(monkeypatch):
    """.ua без RDAP: bootstrap по tld, follow на refer-сервер, разбор простыни."""
    monkeypatch.setattr(who.httpx, 'AsyncClient',
                        _client(lambda url, params: _Resp({}, status_code=404)))
    calls = []

    def sock(server, ask):
        calls.append((server, ask))
        if server == who.WHOIS_BOOTSTRAP:
            return '% IANA\nwhois: whois.nic.ua\n'
        return ('Domain: example.com.ua\nregistrar: Hostmaster PRO\n'
                'created: 2015-01-02\nexpiry date: 2031-01-02\n')

    monkeypatch.setattr(who, '_net_who_socket', sock)
    res = asyncio.run(who.net_who_reg('example.com.ua'))
    assert res['ok'] is True and res['source'] == 'whois'
    assert res['created'] == '2015-01-02' and res['expires'] == '2031-01-02'
    assert res['registrar'] == 'Hostmaster PRO'
    assert calls == [(who.WHOIS_BOOTSTRAP, 'com.ua'), ('whois.nic.ua', 'example.com.ua')]


def test_reg_rdap_expiration_only_still_falls_back(monkeypatch):
    """RDAP отдал только истечение — этого мало: слой идёт в whois за датой регистрации."""
    monkeypatch.setattr(who.httpx, 'AsyncClient', _client(
        lambda url, params: {'events': [{'eventAction': 'expiration',
                                         'eventDate': '2031-01-01T00:00:00Z'}]}))
    monkeypatch.setattr(who, '_net_who_socket', lambda server, ask: 'created: 2001-02-03\n')
    res = asyncio.run(who.net_who_reg('example.com'))
    assert res['source'] == 'whois' and res['created'] == '2001-02-03'


def test_reg_empty_whois_is_not_ok(monkeypatch):
    """Ни RDAP, ни дат в whois — ok False, но источник whois назван."""
    monkeypatch.setattr(who.httpx, 'AsyncClient',
                        _client(lambda url, params: _Resp({}, status_code=404)))
    monkeypatch.setattr(who, '_net_who_socket', lambda server, ask: '% пусто, без refer\n')
    res = asyncio.run(who.net_who_reg('example.com'))
    assert res['ok'] is False and res['source'] == 'whois'
    assert 'не отдал даты' in res['error']


def test_reg_socket_failure_named_by_class(monkeypatch):
    """Порт 43 недоступен — ok False с именем ошибки: «кто не дал» различимо."""
    monkeypatch.setattr(who.httpx, 'AsyncClient',
                        _client(lambda url, params: _Resp({}, status_code=404)))

    def sock(server, ask):
        raise OSError('no route')

    monkeypatch.setattr(who, '_net_who_socket', sock)
    res = asyncio.run(who.net_who_reg('example.com'))
    assert res['ok'] is False and res['error'].startswith('OSError: ')


def test_whois_tld_picks_second_level_for_com_family(monkeypatch):
    """com.ua — не com: для составных TLD bootstrap спрашивает два уровня."""
    asks = []

    def sock(server, ask):
        asks.append(ask)
        return ''

    monkeypatch.setattr(who, '_net_who_socket', sock)
    who._net_who_whois('example.com.ua')      # com.ua
    who._net_who_whois('example.com')         # com
    who._net_who_whois('shop.example.org')    # org — example не составной
    assert asks == ['com.ua', 'com', 'org']


# ————— сводная таблица —————

def test_sweep_layers_dns_and_registry_per_domain(monkeypatch):
    """Слои сходятся в строку; мёртвый домен — строка с error, веер не роняется."""
    async def dns(domain, types=()):
        if domain == 'a.test':
            return {'ok': True, 'domain': domain,
                    'records': {'A': ['1.2.3.4'], 'NS': ['ns1'], 'MX': ['10 mail'],
                                'TXT': ['v=spf1 -all', 'прочее']}}
        return {'ok': False, 'domain': domain,
                'records': {'A': [], 'NS': [], 'MX': [], 'TXT': []}}

    async def reg(domain):
        ok = domain == 'a.test'
        return {'ok': ok, 'domain': domain, 'created': '2011-01-01' if ok else '',
                'expires': '', 'registrar': 'REG LLC' if ok else ''}

    monkeypatch.setattr(who, 'net_who_dns', dns)
    monkeypatch.setattr(who, 'net_who_reg', reg)
    res = asyncio.run(who.net_who_sweep(['a.test', 'b.test']))
    assert res['ok'] is True                                   # живой есть
    a, b = res['rows']
    assert a['spf'] == 'v=spf1 -all' and a['error'] == ''
    assert b['error'] == 'пусто по всем слоям'


@pytest.mark.xfail(strict=True, reason='BUG: DoH отдаёт TXT в кавычках («"v=spf1 …"»), '
                                       'startswith не срабатывает — spf всегда пуст')
def test_sweep_spf_from_quoted_txt_as_doh_delivers(monkeypatch):
    """dns.google кладёт TXT в кавычки — разбор `v=spf1` должен снимать их, а не терять."""
    async def dns(domain, types=()):
        return {'ok': True, 'domain': domain,
                'records': {'A': [], 'NS': [], 'MX': [], 'TXT': ['"v=spf1 -all"']}}

    async def reg(domain):
        return {'ok': False, 'domain': domain, 'created': '', 'expires': '',
                'registrar': ''}

    monkeypatch.setattr(who, 'net_who_dns', dns)
    monkeypatch.setattr(who, 'net_who_reg', reg)
    res = asyncio.run(who.net_who_sweep(['a.test']))
    assert res['rows'][0]['spf'] == 'v=spf1 -all'


# ————— подставные —————

class _Resp:
    """Ответ httpx: json() с правом на ValueError, status_code и text."""

    def __init__(self, js, status_code=200, text=''):
        self._js = js
        self.status_code = status_code
        self.text = text

    def json(self):
        if not isinstance(self._js, dict):
            raise ValueError('не JSON')
        return self._js


class _Done:
    """Завершённый subprocess.run: только stdout."""

    def __init__(self, stdout):
        self.stdout = stdout


def _client(script):
    """Класс-подмена httpx.AsyncClient: script(url, params) → dict | _Resp | исключение."""
    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None):
            item = script(url, params)
            if isinstance(item, BaseException):
                raise item
            return item if isinstance(item, _Resp) else _Resp(item)

    return _Client


def _patch_aa(monkeypatch, ns, rec_a, dig_a, dig=None):
    """dig в PATH есть; рекурсивный DNS — из таблицы; ответ автора — dig_a."""
    monkeypatch.setattr(who.shutil, 'which', lambda name: '/usr/bin/dig')

    async def dns(domain, types):
        return {'ok': True, 'domain': domain,
                'records': {'NS': ns, 'A': rec_a, 'AAAA': []}}

    monkeypatch.setattr(who, 'net_who_dns', dns)

    if dig is None:
        def dig(server, target, rtype):
            values = {'A': dig_a, 'AAAA': [], 'SOA': ['2026071401']}
            return {'aa': True, 'values': values[rtype], 'error': ''}

    monkeypatch.setattr(who, '_net_who_dig', dig)
