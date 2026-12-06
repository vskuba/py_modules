"""Тесты `web_state`: ручка панели → поле ответа — офлайн, httpx подменён.

Проверяется решение модуля, а не httpx: снятие конверта `result`, вход одним
клиентом, разбор поля по пути (ключ, индекс, '*') и словами про промах.
"""
import json

import pytest

import web_.web_state as state
from web_.web_state import _cut, _origin, web_state


class _Resp:
    def __init__(self, status=200, payload=None, text=''):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError('пустой ответ')
        return self._payload


class _Client:
    """Подмена `httpx.Client`: очередь ответов и запись запросов одним клиентом."""

    def __init__(self, queue):
        self.queue, self.calls = queue, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, headers=None, content=None):
        self.calls.append(('POST', url, headers, content))
        return self.queue.pop(0)

    def request(self, method, url, params=None, content=None, headers=None):
        self.calls.append((method, url, params, content, headers))
        return self.queue.pop(0)


def _net(monkeypatch, *responses):
    client = _Client(list(responses))
    monkeypatch.setattr(state.httpx, 'Client', lambda **kw: client)
    return client


# ————— вырезка поля (чистая логика пути) —————

def test_cut_walks_keys_and_indices():
    """Сегмент — ключ словаря или индекс списка; пустой путь — значение как есть."""
    data = {'план': {'параметры': {'шаги': [{'имя': 'один'}, {'имя': 'два'}]}}}
    assert _cut(data, 'план.параметры.шаги.1.имя'.split('.')) == 'два'
    assert _cut(data, []) == data
    assert _cut(['a', 'b'], '1'.split('.')) == 'b'


def test_cut_star_maps_the_whole_list():
    """`'*'` — пройтись по списку, а не выбрать один элемент."""
    assert _cut([{'n': 1}, {'n': 2}], ['*', 'n']) == [1, 2]
    assert _cut({'a': [{'x': 1}, {'x': 2}]}, ['a', '*', 'x']) == [1, 2]


def test_cut_errors_name_the_path():
    """Промах словами о конкретном сегменте: поля нет / индекса нет / дальше не объект."""
    with pytest.raises(KeyError, match="поля 'нет' в ответе нет"):
        _cut({'есть': 1}, ['нет'])
    with pytest.raises(KeyError, match="индекса '5'"):
        _cut([1, 2], ['5'])
    with pytest.raises(KeyError, match='не объект'):
        _cut('строка вместо объекта', ['дальше'])


def test_origin_trims_to_scheme_and_host():
    assert _origin('http://localhost:8013/api/state?x=1') == 'http://localhost:8013'


# ————— запрос к ручке (клиент подменён) —————

def test_result_envelope_stripped_silently(monkeypatch):
    """Конверт `{'result': …}` снимается молча; без конверта — ответ целиком."""
    _net(monkeypatch, _Resp(payload={'result': {'a': 1}}))
    assert web_state('http://p.test/api/x', login=False) == {'a': 1}
    _net(monkeypatch, _Resp(payload={'напрямую': True}))
    assert web_state('http://p.test/api/x', login=False) == {'напрямую': True}
    _net(monkeypatch, _Resp(payload=[1, 2]))
    assert web_state('http://p.test/api/x', login=False) == [1, 2]


def test_field_cuts_inside_the_answer(monkeypatch):
    """`field` режет прямо из ответа, без ручного json-разбора."""
    _net(monkeypatch, _Resp(payload={'result': {'план': {'шаги': [10, 20]}}}))
    assert web_state('http://p.test/api/state', login=False,
                     field='план.шаги.1') == 20


def test_login_goes_first_with_the_same_client(monkeypatch):
    """Вход — POST на origin+login_url JSON'ом, затем ручка тем же клиентом (куки его же)."""
    client = _net(monkeypatch, _Resp(payload={'ok': True}),
                   _Resp(payload={'result': 'данные'}))
    out = web_state('http://p.test:8013/api/state',
                    login={'username': 'admin', 'password': 'pw'})
    assert out == 'данные'
    verb, url, headers, content = client.calls[0]
    assert verb == 'POST' and url == 'http://p.test:8013/auth/login'
    assert json.loads(content) == {'username': 'admin', 'password': 'pw'}
    assert client.calls[1][0] == 'GET' and len(client.calls) == 2


def test_login_false_skips_auth_and_bad_login_raises(monkeypatch):
    """`login=False` — ручка без входа; не-2xx на входе — RuntimeError словами."""
    client = _net(monkeypatch, _Resp(payload={'result': 1}))
    web_state('http://p.test/open', login=False)
    assert [c[0] for c in client.calls] == ['GET']

    _net(monkeypatch, _Resp(status=401, text='нет доступа'))
    with pytest.raises(RuntimeError, match='вход не вышел: 401'):
        web_state('http://p.test/api', login={'username': 'a', 'password': 'b'})


def test_endpoint_error_named_with_body(monkeypatch):
    """Ручка ответила 500 — RuntimeError с кодом и началом тела, а не молчаливый None."""
    _net(monkeypatch, _Resp(payload={'ok': True}),
         _Resp(status=500, text='Internal: division by zero'))
    with pytest.raises(RuntimeError, match='ответил 500|division'):
        web_state('http://p.test/api', login={'username': 'a', 'password': 'b'})


def test_json_body_and_params_reach_the_request(monkeypatch):
    """Пишущая ручка: тело — JSON байтами с Content-Type, params — query-доводом."""
    client = _net(monkeypatch, _Resp(payload={'result': 'ok'}))
    web_state('http://p.test/api/save', login=False, method='POST',
              json_body={'имя': 'значение'}, params={'persona': 'diana'})
    verb, url, params, content, headers = client.calls[0]
    assert verb == 'POST' and params == {'persona': 'diana'}
    assert json.loads(content) == {'имя': 'значение'}    # ensure_ascii: кириллица живая
    assert headers == {'Content-Type': 'application/json'}
