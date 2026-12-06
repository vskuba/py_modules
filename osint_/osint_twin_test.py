"""Тесты `osint_twin` — офлайн: слои проб и кластеризация близнецов.

DNS (net_who_dns) и httpx.Client подставные; проверяются отсечение хоста,
/24 из A-записи, правила хеширования слоёв (200 vs мусор, 404-тело), подписи
из разметки (в скриптах при deep) и union-find в `osint_twin_group`.
"""
import hashlib

import httpx
import pytest

import osint_.osint_twin as twin
from osint_.osint_twin import (_get, _scripts, _sha, osint_twin_group,
                               osint_twin_probe, OSINT_TWIN_404)


# ————— мелочь —————

def test_sha_empty_and_prefix():
    """Пустое — пусто; иначе — 12 первых символов sha1."""
    assert _sha(b'') == ''
    assert _sha(b'abc') == hashlib.sha1(b'abc').hexdigest()[:12]


def test_get_falls_back_to_http_and_reports_failure():
    """https упал — тот же адрес по http; оба упали — (None, b'')."""
    calls = []
    client = _Client({
        'https://h.example/robots.txt': httpx.ConnectError('tls down'),
        'http://h.example/robots.txt': (200, b'User-agent: *'),
    }, calls)
    assert _get(client, 'https://h.example/robots.txt') == (200, b'User-agent: *')
    assert calls == ['https://h.example/robots.txt', 'http://h.example/robots.txt']

    client = _Client({}, calls)
    assert _get(client, 'https://dead.example/') == (None, b'')


def test_scripts_same_host_only_dedup_and_limit():
    """Берутся скрипты только того же хоста, дедуп, срез по limit."""
    html = b'''<script src="/a.js"></script><script src="/a.js"></script>
        <script src="sub/b.js"></script>
        <script src="https://cdn.io/c.js"></script>'''
    got = _scripts(html, 'https://h.example')
    assert got == ['https://h.example/a.js', 'https://h.example/sub/b.js']
    many = b''.join(b'<script src="/s%d.js"></script>' % i for i in range(9))
    assert len(_scripts(many, 'https://h.example', limit=6)) == 6


# ————— проба одного сайта —————

def _probe_table(host='a.example', home=b'<p>clean</p>', robots=(200, b'User-agent: *'),
                 favicon=(200, b'ICON'), nf=(404, b'404 page'), **extra):
    return {
        f'https://{host}/': (200, home),
        f'https://{host}/robots.txt': robots,
        f'https://{host}/favicon.ico': favicon,
        f'https://{host}' + OSINT_TWIN_404: nf,
        **extra,
    }


def _run_probe(monkeypatch, table, dns=('1.2.3.4',), deep=False, target=None):
    async def fake_dns(domain, types=('A',)):
        if dns == 'fail':
            raise RuntimeError('doh down')
        return {'ok': True, 'domain': domain, 'records': {'A': list(dns)}}

    monkeypatch.setattr(twin, 'net_who_dns', fake_dns)
    monkeypatch.setattr(twin.httpx, 'Client', lambda **_: _Client(table, []))
    return osint_twin_probe(target or f'https://{table_key_host(table)}/x', deep=deep)


def table_key_host(table):
    return next(iter(table)).removeprefix('https://').split('/')[0]


def test_probe_layers_and_net_slice(monkeypatch):
    """Хост срезан из url; /24 из A-записи; слои хешируются по своим правилам."""
    res = _run_probe(monkeypatch, _probe_table(
        home=b'<footer>Created by Studio X</footer>'))
    assert res['target'] == 'a.example' and res['error'] == ''
    assert res['ip'] == '1.2.3.4' and res['net'] == '1.2.3.0/24'
    assert res['robots'] == _sha(b'User-agent: *')
    assert res['favicon'] == _sha(b'ICON')
    assert res['notfound'] == _sha(b'404 page')     # 404 — не причина молчать
    assert res['marks'] == ['created by studio x']
    assert res['footer'] == _sha(b'created by studio x')
    assert res['ok']


def test_probe_blank_and_missing_layers_stay_empty(monkeypatch):
    """Пустые тела и 404-слои — пустые хеши; ok держится на живом слое."""
    res = _run_probe(monkeypatch, _probe_table(robots=(200, b'   '),
                                               favicon=(404, b'nope'),
                                               nf=(None, b''),
                                               home=b'<html>body</html>'))
    assert res['robots'] == '' and res['favicon'] == '' and res['notfound'] == ''
    assert res['footer'] == '' and res['ok']          # ip есть


def test_probe_dns_failure_does_not_stop_layers(monkeypatch):
    """DoH упал — ошибка `dns: …` в строке, но побайтные слои сняты, ok=True."""
    res = _run_probe(monkeypatch, _probe_table(), dns='fail')
    assert res['error'] == 'dns: doh down' and res['ip'] == '' and res['net'] == ''
    assert res['robots'] == _sha(b'User-agent: *') and res['ok']


def test_probe_deep_pulls_footer_from_host_script(monkeypatch):
    """SPA: подвала в html нет, но он в скрипте того же хоста — deep его достаёт."""
    home = b'<html><script src="/app.js"></script></html>'
    table = _probe_table(home=home,
                         **{'https://a.example/app.js':
                            (200, '/* © Studio Y */'.encode('utf-8'))})
    res = _run_probe(monkeypatch, table, deep=True)
    assert any(m.startswith('© studio y') for m in res['marks']) and res['footer']

    assert _run_probe(monkeypatch, table, deep=False)['marks'] == []


# ————— кластеризация —————

def _fake_table(**layers):
    """Пробы-подделка: target → слои; остальное по умолчанию пусто/ok."""
    def fake(target, *, timeout, deep):
        return {'ok': True, 'target': target, 'ip': '', 'net': '', 'robots': '',
                'favicon': '', 'notfound': '', 'footer': '', 'marks': [], 'error': '',
                **layers[target]}
    return fake


def test_group_unions_chains_and_lists_shares(monkeypatch):
    """A= robots с B, B= favicon с C → один кластер из трёх; соло-хеши из shares выпали."""
    table = _fake_table(
        a={'robots': 'R'},
        b={'robots': 'R', 'favicon': 'F'},
        c={'favicon': 'F'},
        d={'footer': 'ONLY-D'},
    )
    monkeypatch.setattr(twin, 'osint_twin_probe', table)
    res = osint_twin_group(['a', 'b', 'c', 'd'])
    assert res['ok'] and len(res['probes']) == 4
    assert res['shares'] == {'net': {}, 'robots': {'R': ['a', 'b']},
                             'favicon': {'F': ['b', 'c']}, 'notfound': {}, 'footer': {}}
    assert res['clusters'] == [{'members': ['a', 'b', 'c'],
                                'via': {'robots': 'R', 'favicon': 'F'}}]


def test_group_clusters_sorted_big_first_and_string_input(monkeypatch):
    """Крупный кластер раньше; одиночная строка — проба без кластеров."""
    table = _fake_table(
        w1={'robots': 'W'}, w2={'robots': 'W'},
        x1={'net': 'X'}, x2={'net': 'X'}, x3={'net': 'X'},
    )
    monkeypatch.setattr(twin, 'osint_twin_probe', table)
    res = osint_twin_group(['w1', 'w2', 'x1', 'x2', 'x3'])
    assert [len(c['members']) for c in res['clusters']] == [3, 2]

    solo = _fake_table(solo={'robots': 'Z'})
    monkeypatch.setattr(twin, 'osint_twin_probe', solo)
    res = osint_twin_group('solo')
    assert res['probes'][0]['target'] == 'solo' and res['clusters'] == []


def test_group_failed_probe_stays_out_of_clusters(monkeypatch):
    """Не-ок проба в union-find не попадает: с ней пачка не падает и не склеивается."""
    def fake(target, *, timeout, deep):
        # у живой пробы один слой, у мёртвой — пустота (так и у probe: слой ⇒ ok)
        return {'ok': target == 'alive', 'target': target, 'ip': '', 'net': '',
                'robots': 'R' if target == 'alive' else '', 'favicon': '',
                'notfound': '', 'footer': '', 'marks': [], 'error': ''}

    monkeypatch.setattr(twin, 'osint_twin_probe', fake)
    res = osint_twin_group(['alive', 'dead'])
    assert res['shares']['robots'] == {}     # хеш в единственном числе — не shared
    assert res['clusters'] == []


# ————— подставные —————


class _Client:
    """httpx.Client-подделка: таблица url → (status, bytes) | исключение; прочее — ConnectError."""

    def __init__(self, table, calls):
        self.table, self.calls = table, calls

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, **_):
        self.calls.append(url)
        item = self.table.get(url, httpx.ConnectError('no route'))
        if isinstance(item, Exception):
            raise item
        code, body = item
        if code is None:
            raise httpx.ConnectError('down')
        return _Resp(code, body)


class _Resp:
    def __init__(self, status_code, content):
        self.status_code, self.content = status_code, content
