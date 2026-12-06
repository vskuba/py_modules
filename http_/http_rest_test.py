"""Тесты REST-разведки: угадывание заголовка ключа, разбор zod-ошибки, поиск схемы."""
import io
import json
import urllib.error
import urllib.request

import pytest

import http_.http_rest as rest
from http_.http_rest import http_rest_call, http_rest_schema

URL = 'https://api.shop.test/v1/orders'


class _Resp:
    """Ответ urllib: `status` и `read()` — как у настоящего HTTPResponse."""

    def __init__(self, payload, status=200):
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(payload, code):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return urllib.error.HTTPError('https://x.test', code, 'fail', None, io.BytesIO(raw))


@pytest.fixture
def fake_net(monkeypatch):
    """Меняет `urlopen` и кэш заголовков: запросы пишутся в список, ответы по порядку."""
    monkeypatch.setattr(rest, '_http_rest_tried', {})

    def start(*replies):
        sent, queue = [], list(replies)

        def fake(req, timeout=None):
            sent.append(req)
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(urllib.request, 'urlopen', fake)
        return sent
    return start


# ————— угадывание заголовка ключа —————

def test_plain_call_sends_json_headers_without_auth(fake_net):
    sent = fake_net(_Resp({'items': []}))
    got = http_rest_call(URL)
    assert got == {'ok': True, 'status': 200, 'body': {'items': []}}
    req = sent[0]
    assert req.get_header('Content-type') == 'application/json'
    assert req.get_header('Accept') == 'application/json'
    assert req.get_header('Authorization') is None
    assert req.full_url == URL


def test_body_goes_json_encoded_and_remembers_method(fake_net):
    sent = fake_net(_Resp({'id': 1}))
    http_rest_call(URL, 'POST', body={'sku': 'A1'})
    assert json.loads(sent[0].data) == {'sku': 'A1'}
    assert sent[0].get_method() == 'POST'


def test_extra_headers_pass_through(fake_net):
    sent = fake_net(_Resp({}))
    http_rest_call(URL, headers={'X-Trace-Id': 't-1'})
    assert sent[0].get_header('X-trace-id') == 't-1'


def test_auth_tries_x_api_key_first(fake_net):
    sent = fake_net(_Resp({'ok': 1}))
    assert http_rest_call(URL, auth='K')['ok']
    assert len(sent) == 1
    assert sent[0].get_header('X-api-key') == 'K'          # первый кандидат из пары
    assert sent[0].get_header('Authorization') is None


def test_auth_falls_to_bearer_and_remembers_it(fake_net):
    sent = fake_net(_http_error({'message': 'denied'}, 401), _Resp({'ok': 1}))
    assert http_rest_call(URL, auth='K')['ok']
    assert len(sent) == 2                                  # первый заголовок не приняли
    assert sent[1].get_header('Authorization') == 'Bearer K'
    assert rest._http_rest_tried['api.shop.test'] == 'Authorization: Bearer'


def test_remembered_header_used_first_next_time(fake_net):
    rest._http_rest_tried['api.shop.test'] = 'Authorization: Bearer'
    sent = fake_net(_Resp({'ok': 1}))
    http_rest_call(URL, auth='K')
    assert len(sent) == 1                                  # гадать заново не надо
    assert sent[0].get_header('Authorization') == 'Bearer K'


def test_both_headers_rejected_reports_last_attempt(fake_net):
    sent = fake_net(_http_error({'message': 'denied'}, 401))
    got = http_rest_call(URL, auth='K')
    assert not got['ok'] and got['status'] == 401
    assert "ключ не принят заголовком 'Authorization: Bearer'" in got['message']
    assert len(sent) == 2


def test_no_auth_never_sends_key_headers(fake_net):
    sent = fake_net(_Resp({'ok': 1}))
    http_rest_call(URL)
    assert sent[0].get_header('X-api-key') is None


# ————— ответы: от валидации до недоступности —————

def test_zod_error_becomes_missing_fields(fake_net):
    """`issues` с path/expected — это скелет тела: вызывающий достроит его и повторит."""
    fake_net(_http_error({'error': {'message': 'bad body', 'issues': [
        {'path': ['body', 'email'], 'expected': 'string'},
        {'path': 'name', 'expected': 'string'},
    ]}}, 400))
    got = http_rest_call(URL, 'POST', body={})
    assert not got['ok'] and got['status'] == 400
    assert got['message'] == 'bad body'
    assert got['missing'] == {"['body', 'email']": 'string', 'name': 'string'}


def test_plain_error_keeps_code_and_raw(fake_net):
    fake_net(_http_error({'detail': 'not found'}, 404))
    got = http_rest_call(URL)
    assert not got['ok'] and got['status'] == 404 and got['missing'] == {}
    assert 'not found' in got['raw']


def test_non_json_success_body_stays_undecoded(fake_net):
    """На успех тело не декодируется: не-JSON приходит как есть, байтеами."""
    fake_net(_Resp(b'text/html page'))
    assert http_rest_call(URL)['body'] == b'text/html page'


def test_host_unreachable_is_status_zero(fake_net):
    fake_net(urllib.error.URLError('no route'))
    got = http_rest_call(URL)
    assert not got['ok'] and got['status'] == 0 and 'no route' in got['message']


# ————— схема: перебор кандидатов —————

def test_schema_stops_at_first_candidate_with_paths(monkeypatch):
    asked = []

    def fake_call(url, method='GET', body=None, auth=None, headers=None):
        asked.append(url)
        if url == 'https://api.shop.test/openapi.json':     # схема не на первой подсказке
            return {'ok': True, 'status': 200,
                    'body': {'paths': {'/api/orders': {'get': {}}, '/api/ping': {'get': {},
                                                                                 'post': {}}}}}
        return {'ok': False, 'status': 404, 'message': '', 'missing': {}}

    monkeypatch.setattr(rest, 'http_rest_call', fake_call)
    got = http_rest_schema(URL)
    assert got['found'] == 'https://api.shop.test/openapi.json'   # корень взят из url, не из ручки
    assert got['routes'] == ['GET /api/orders', 'GET /api/ping', 'POST /api/ping']
    assert asked[:2] == ['https://api.shop.test/api/openapi.json',
                         'https://api.shop.test/openapi.json']    # порядок кандидатов соблюдён


def test_schema_without_openapi_is_honest_probe(monkeypatch):
    asked = []

    def fake_call(url, method='GET', body=None, auth=None, headers=None):
        asked.append(url)
        return {'ok': False, 'status': 404, 'message': '', 'missing': {}}

    monkeypatch.setattr(rest, 'http_rest_call', fake_call)
    assert http_rest_schema(URL) == {'found': None, 'routes': []}
    assert len(asked) == len(rest._HTTP_REST_SCHEMA_CANDIDATES)   # все стучались, ничего не нашли


def test_schema_openapi_without_paths_is_not_found(monkeypatch):
    monkeypatch.setattr(rest, 'http_rest_call',
                        lambda url, **kw: {'ok': True, 'status': 200, 'body': {'info': {}}})
    assert http_rest_schema(URL)['found'] is None
