"""Тесты одного шага heartbeat: подстановка меток, разбор ответа, сборка запроса (без сети)."""
import asyncio

import pytest

import http_.http_heartbeat_step as step_mod
from http_.http_heartbeat_step import (http_heartbeat_step_call, http_heartbeat_step_json,
                                       http_heartbeat_step_ok)


class _Resp:
    def __init__(self, status=200, text='', payload=None):
        self.status_code = status
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError('не JSON')
        return self._payload


class _Client:
    """Записыватель: вместо сети — список ушедших запросов."""

    def __init__(self):
        self.calls = []

    async def get(self, url, **kw):
        self.calls.append(('GET', url, None, kw))
        return 'resp'

    async def request(self, method, url, content=None, **kw):
        self.calls.append((method, url, content, kw))
        return 'resp'


def _call(client, config, step, cookies=None, values=None):
    return asyncio.run(http_heartbeat_step_call(client, config, step, cookies, values))


# ————— метки в адресе и теле —————

def test_fill_replaces_cookie_and_value_tokens():
    """`{cookie:NAME}` берётся из cookie, `{ИМЯ}` — из values вызывающего."""
    got = step_mod._fill('/u/{uid}/beat?c={cookie:sid}', {'sid': 's3cr3t'}, {'uid': 42})
    assert got == '/u/42/beat?c=s3cr3t'


def test_fill_without_braces_returns_as_is():
    assert step_mod._fill('/services/beat', {}, {}) == '/services/beat'


def test_fill_unresolved_token_raises_instead_of_sending_braces():
    """Непогашенная метка — явный отказ: сайт прочтёт `{uid}` как битый адрес молча."""
    with pytest.raises(ValueError, match='uid'):
        step_mod._fill('/u/{uid}/beat', {'sid': 'x'}, {})


def test_call_token_from_cookies_reaches_url():
    """Метка гасится и в шаге: адрес уходит без фигурных скобок."""
    client = _Client()
    _call(client, {'base': 'https://site.test'},
          {'path': '/presence/{cookie:sid}'}, {'sid': 'abc'})
    assert client.calls[0][1] == 'https://site.test/presence/abc'


def test_call_unresolved_token_sends_nothing():
    client = _Client()
    with pytest.raises(ValueError):
        _call(client, {'base': 'https://site.test'}, {'path': '/u/{uid}'}, {}, {})
    assert client.calls == []


# ————— разбор ответа: json и признаки —————

def test_step_json_non_json_is_empty_dict():
    assert http_heartbeat_step_json(_Resp(text='not json')) == {}
    assert http_heartbeat_step_json(None) == {}
    assert http_heartbeat_step_json(_Resp(payload={'auth': 'x'})) == {'auth': 'x'}


def test_step_json_not_dict_payload_is_empty():
    """Список на месте объекта — тоже пусто: вызывающий ждёт словарь, не тип из сети."""
    class _ListResp:
        def json(self):
            return ['a']

    assert http_heartbeat_step_json(_ListResp()) == {}


# ————— step_ok: три приметы —————

def test_ok_none_is_not_alive():
    assert http_heartbeat_step_ok({'path': '/x'}, None) is False


def test_ok_auth_field_true_and_false():
    assert http_heartbeat_step_ok({'auth_field': 'auth'},
                                  _Resp(payload={'auth': 'token'})) is True
    assert http_heartbeat_step_ok({'auth_field': 'auth'},
                                  _Resp(payload={'auth': ''})) is False   # гость: поле пустое


def test_ok_mark_in_plain_text():
    assert http_heartbeat_step_ok({'ok_mark': '//OK'}, _Resp(text='//OK')) is True
    assert http_heartbeat_step_ok({'ok_mark': '//OK'}, _Resp(text='//NO')) is False


def test_ok_default_only_two_xx_counts():
    """Без примет: 2xx — жив, 302 на форму входа — нет (иначе гость выглядел бы вошедшим)."""
    assert http_heartbeat_step_ok({'path': '/beat'}, _Resp(status=200)) is True
    assert http_heartbeat_step_ok({'path': '/beat'}, _Resp(status=302)) is False
    assert http_heartbeat_step_ok({'path': '/beat'}, _Resp(status=404)) is False


# ————— сборка и отправка запроса —————

def test_call_without_step_returns_none():
    assert _call(_Client(), {'base': 'https://site.test'}, None) is None
    assert _call(_Client(), {'base': 'https://site.test'}, {}) is None


def test_call_infers_post_from_body_get_without():
    client = _Client()
    _call(client, {'base': 'https://site.test'}, {'path': '/beat'}, {})
    assert client.calls[0][0] == 'GET'
    _call(client, {'base': 'https://site.test'}, {'path': '/beat', 'body': 'mode=online'}, {})
    method, url, content, kw = client.calls[1]
    assert (method, content) == ('POST', 'mode=online')


def test_call_step_base_beats_config_base():
    client = _Client()
    _call(client, {'base': 'https://site.test/'},
          {'path': '/connection', 'base': 'https://chat.site.test/'}, {})
    assert client.calls[0][1] == 'https://chat.site.test/connection'


def test_call_explicit_method_wins_and_sends_body():
    client = _Client()
    _call(client, {'base': 'https://site.test'},
          {'path': '/x', 'method': 'put', 'body': 'a=1'}, {})
    assert client.calls[0][:3] == ('PUT', 'https://site.test/x', 'a=1')


def test_call_merges_headers_step_wins():
    client = _Client()
    _call(client, {'base': 'https://site.test', 'headers': {'Referer': 'r', 'X-A': 'cfg'}},
          {'path': '/beat', 'headers': {'X-A': 'step'}}, {'sid': 's'})
    _, _, _, kw = client.calls[0]
    assert kw['headers'] == {'Referer': 'r', 'X-A': 'step'}
    assert kw['cookies'] == {'sid': 's'}          # cookie — параметром запроса, не клиентом


def test_call_no_redirect_key_switches_follow():
    client = _Client()
    _call(client, {'base': 'https://site.test'}, {'path': '/beat', 'no_redirect': True}, {})
    assert client.calls[0][3].get('follow_redirects') is False
    _call(client, {'base': 'https://site.test'}, {'path': '/beat'}, {})
    assert 'follow_redirects' not in client.calls[1][3]
