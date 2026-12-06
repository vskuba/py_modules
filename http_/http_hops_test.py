"""Тесты обхода редиректов: hop за hop без follow_redirects, формы переходов, сводка (без сети)."""
import httpx
import pytest

import http_.http_hops as hops
from http_.http_hops import _hops_cross, _hops_form, http_hops_matrix, http_hops_trace


class _Resp:
    def __init__(self, status, location=None):
        self.status_code = status
        self.headers = {'location': location} if location else {}


class _Client:
    """Подмена httpx.Client: по списку ответов, каждый следующий hop — следующий ответ."""

    script, seen_kwargs = [], []

    def __init__(self, **kwargs):
        _Client.seen_kwargs.append(kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, method, url):
        item = _Client.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Resp(*item)


@pytest.fixture
def client_script(monkeypatch):
    def start(script):
        _Client.script = list(script)
        _Client.seen_kwargs = []
        monkeypatch.setattr(hops.httpx, 'Client', _Client)
        return _Client
    return start


def test_trace_walks_chain_and_stops_on_200(client_script):
    client_script([(301, 'https://b.test/x'), (302, '/y'), (200, None)])
    got = http_hops_trace('https://a.test')
    assert [h['code'] for h in got['hops']] == [301, 302, 200]
    assert got['final'] == 'https://b.test/y'      # относительный Location доигран до адреса
    assert got['ok'] and got['error'] == ''


def test_trace_client_does_not_follow_redirects(client_script):
    """Клиент обязан ходить вручную: follow_redirects выключен, иначе цепочка не видна."""
    client_script([(200, None)])
    http_hops_trace('https://a.test', method='HEAD')
    assert _Client.seen_kwargs[0]['follow_redirects'] is False
    assert _Client.seen_kwargs[0]['timeout'] > 0


def test_trace_loop_is_cut_at_max_hops(client_script):
    client_script([(301, f'https://a.test/i?n={i}') for i in range(20)])
    got = http_hops_trace('https://a.test', max_hops=2)
    assert not got['ok']
    assert 'более 2 переходов' in got['error']
    assert len(got['hops']) == 3                    # max_hops+1 заявка — и стоп


def test_trace_network_error_is_named(client_script):
    client_script([(301, 'https://b.test/x'), httpx.ConnectError('proxy refused')])
    got = http_hops_trace('https://a.test')
    assert not got['ok']
    assert got['error'] == 'ConnectError'
    assert len(got['hops']) == 1                    # первый hop пройден, второй упал


def test_trace_cross_is_computed_across_chain(client_script):
    client_script([(301, 'https://b.test/x'), (200, None)])
    assert http_hops_trace('https://a.test')['cross'] == 'domain'


# ————— формы: чистая арифметика имён —————

def test_form_www_direction():
    assert _hops_form('https://a.test', 'https://www.a.test') == 'to_www'
    assert _hops_form('https://www.a.test', 'https://a.test') == 'to_apex'
    assert _hops_form('https://www.a.test', 'https://www.a.test/x') == 'same_form'
    assert _hops_form('https://a.test', 'https://b.test') == 'same_form'   # кросс считает _hops_cross


def test_cross_domain_wins_over_scheme():
    assert _hops_cross('https://www.a.test', 'http://www.a.test') == 'scheme'
    assert _hops_cross('https://a.test', 'https://b.test') == 'domain'
    assert _hops_cross('https://a.test', 'https://a.test/x') == ''


# ————— матрица —————

def _row(start, final, code=200, ok=True, cross='', error=''):
    return {'ok': ok, 'start': start, 'hops': [{'url': start, 'code': code}],
            'code': code, 'final': final, 'cross': cross, 'error': error}


def test_matrix_rows_keep_order_and_summary_counts(monkeypatch):
    rows = {
        'https://a.test': _row('https://a.test', 'https://a.test/x'),
        'https://www.b.test': _row('https://www.b.test', 'https://b.test', code=301),
        'https://c.test': _row('https://c.test', 'https://b.test', cross='domain'),
        'https://d.test': _row('https://d.test', 'https://d.test', ok=False, code=0, error='ConnectError'),
    }
    monkeypatch.setattr(hops, 'http_hops_trace', lambda u, method='GET', **kw: rows[u])
    got = http_hops_matrix(list(rows))
    assert [r['start'] for r in got['rows']] == list(rows)   # порядок входа сохранён
    s = got['summary']
    assert s['dead'] == 1
    assert s['to_apex'] == 1 and s['cross_domain'] == 1
    assert s['same_form'] == 2                               # a.test и кросс-домен: форма та же
    assert got['ok']


def test_matrix_dead_when_nothing_alive(monkeypatch):
    rows = {'https://d.test': _row('https://d.test', '', ok=False, code=0, error='x')}
    monkeypatch.setattr(hops, 'http_hops_trace', lambda u, method='GET', **kw: rows[u])
    got = http_hops_matrix(['https://d.test'])
    assert not got['ok'] and got['summary']['dead'] == 1


def test_matrix_bad_final_code_counts_as_dead(monkeypatch):
    """500 в конце цепочки — домен мёртв для сводки, хоть цепочка и пройдена."""
    rows = {'https://e.test': _row('https://e.test', 'https://e.test', code=500)}
    monkeypatch.setattr(hops, 'http_hops_trace', lambda u, method='GET', **kw: rows[u])
    got = http_hops_matrix(['https://e.test'])
    assert got['summary']['dead'] == 1                       # в сводке — мёртв
    assert got['ok']                                         # но обход-то состоялся
