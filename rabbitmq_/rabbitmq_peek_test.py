"""Тесты rabbitmq_peek: тело запроса peek (главное — ack_requeue_true), лента смертей, CLI — офлайн.

`rabbitmq_mgmt_request` подменён: проверяется, ЧТО модуль шлёт management-API и РАСКЛАДЫВАЕТ
в ответе. `POST …/get` с `ackmode: ack_requeue_false` удаляет сообщения — эти тесты держат
зашитый `ack_requeue_true` и запрещают peek'у обрастать параметром «забрать навсегда».
"""
import inspect
import json
import runpy
import sys
import urllib.request

import pytest

import rabbitmq_.rabbitmq_peek as peek

CONF = {'prod': {'host': 'rb.example.com', 'user': 'u', 'password': 'p', 'port': 443}}


# ————— запрос peek —————


def test_peek_unknown_env_lists_known():
    with pytest.raises(RuntimeError, match=r"среды 'stage' нет в конфиге; есть: prod"):
        peek.rabbitmq_peek('stage', 'v', 'q', conf=CONF)


def test_peek_posts_get_endpoint_with_vhost_quoted(monkeypatch):
    """Эндпоинт — POST /api/queues/{vhost}/{queue}/get, vhost и queue экранированы (не GET get_messages)."""
    calls = _capture(monkeypatch)

    peek.rabbitmq_peek('prod', '/', 'apm_dl', 2, conf=CONF)

    call = calls[0]
    assert call['method'] == 'POST' and call['scheme'] == 'https'
    assert call['path'] == 'queues/%2F/apm_dl/get'
    assert call['host'] == 'rb.example.com' and call['port'] == 443


def test_peek_body_is_requeue_safe_and_bounded(monkeypatch):
    """Тело: ack_requeue_true (сообщения остаются), encoding auto, truncate 8192, count целым."""
    calls = _capture(monkeypatch)

    peek.rabbitmq_peek('prod', 'vh', 'dlq', '3', conf=CONF)

    body = calls[0]['body']
    assert body['ackmode'] == 'ack_requeue_true'
    assert body['encoding'] == 'auto' and body['truncate'] == peek.PEEK_TRUNCATE
    assert body['count'] == 3  # строковый count из CLI приводится к int


def test_peek_has_no_way_to_take_messages_out(monkeypatch):
    """У peek нет ни параметра ackmode, ни иного канала в тело: забрать навсегда — нельзя."""
    params = inspect.signature(peek.rabbitmq_peek).parameters

    assert list(params) == ['env', 'vhost', 'queue', 'count', 'conf']
    calls = _capture(monkeypatch)
    peek.rabbitmq_peek('prod', 'vh', 'q', conf=CONF)
    assert calls[0]['body']['ackmode'] == 'ack_requeue_true'


def test_peek_error_becomes_runtime_error(monkeypatch):
    _capture(monkeypatch, results=[(None, 'HTTP 401')])

    with pytest.raises(RuntimeError, match='HTTP 401'):
        peek.rabbitmq_peek('prod', 'vh', 'q', conf=CONF)


# ————— разбор ответа —————


def test_peek_maps_message_fields_with_defaults(monkeypatch):
    """Поля сообщения — как есть; отсутствующие не выдумываются: '' / False / лента пустая."""
    _capture(monkeypatch, results=[([{'payload': 'body1', 'routing_key': 'rk',
                                      'redelivered': True,
                                      'properties': {'x-death': [
                                          {'dlq': [{'reason': 'rejected',
                                                    'time': '2026-11-19 10:00:00'}]}]}},
                                     {}], None)])

    msgs = peek.rabbitmq_peek('prod', 'vh', 'q', conf=CONF)

    assert msgs[0]['payload'] == 'body1' and msgs[0]['routing_key'] == 'rk'
    assert msgs[0]['redelivered'] is True and msgs[0]['exchange'] == ''
    assert msgs[0]['deaths'] == ['rejected @ 2026-11-19 10:00:00 -> dlq']
    assert msgs[1] == {'payload': '', 'payload_encoding': '', 'routing_key': '',
                       'exchange': '', 'redelivered': False, 'deaths': []}


def test_peek_no_messages_is_empty_list(monkeypatch):
    _capture(monkeypatch, results=[(None, None)])

    assert peek.rabbitmq_peek('prod', 'vh', 'q', conf=CONF) == []


# ————— лента смертей —————


def test_deaths_orders_queues_and_events_into_lenta():
    """x-death -> «reason @ время -> очередь», свежие первыми, порядок словаря сохранён."""
    msg = {'properties': {'x-death': [
        {'dlq_a': [{'reason': 'expired', 'time': 't1'}, {'reason': 'rejected', 'time': 't2'}]},
        {'dlq_b': [{'reason': 'rejected'}]},
    ]}}

    assert peek._deaths(msg) == ['expired @ t1 -> dlq_a', 'rejected @ t2 -> dlq_a',
                                 'rejected @ ? -> dlq_b']


@pytest.mark.parametrize('msg', [
    {},                                        # нет properties
    {'properties': None},                      # null вместо dict
    {'properties': {'x-death': None}},         # x-death null
    {'properties': {'x-death': [{'q': None}]}},  # событий нет — и ленты нет
])
def test_deaths_silent_without_death_record(msg):
    """У живого сообщения x-death нет в любых ипостасях — пустая лента, не падение."""
    assert peek._deaths(msg) == []


# ————— CLI —————


def test_cli_peek_prints_deaths_and_pretty_json(tmp_path, monkeypatch, capsys):
    """CLI: шапка с routing_key/redelivered, строки «смерть», json payload'а с отступами, код 0."""
    cfg = _conf_file(tmp_path)
    messages = [{'payload': '{"amount": 1}', 'routing_key': 'rk', 'exchange': 'ex',
                 'redelivered': True, 'payload_encoding': 'string',
                 'properties': {'x-death': [{'dlq': [{'reason': 'rejected',
                                                      'time': 't'}]}]}}]
    _urlopen(monkeypatch, messages)
    monkeypatch.setattr(sys, 'argv', ['rabbitmq_peek', '--env', 'prod', '--vhost', 'vh',
                                      '--queue', 'dlq', '--count', '1', '--config', cfg])

    sys.modules.pop('rabbitmq_.rabbitmq_peek', None)  # runpy иначе шумит о втором заходе
    with pytest.raises(SystemExit) as exc:
        runpy.run_module('rabbitmq_.rabbitmq_peek', run_name='__main__')

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "routing_key='rk'" in out and 'redelivered=True' in out
    assert 'смерть: rejected @ t -> dlq' in out
    assert '"amount": 1' in out  # payload разобран и отпечатан с отступами


def test_cli_peek_empty_queue_says_pusto(tmp_path, monkeypatch, capsys):
    """Пустая очередь — явное «пусто», а не молчание: отсутствие и поломка различимы."""
    cfg = _conf_file(tmp_path)
    _urlopen(monkeypatch, [])
    monkeypatch.setattr(sys, 'argv', ['rabbitmq_peek', '--env', 'prod', '--vhost', 'vh',
                                      '--queue', 'dlq', '--config', cfg])

    sys.modules.pop('rabbitmq_.rabbitmq_peek', None)
    with pytest.raises(SystemExit):
        runpy.run_module('rabbitmq_.rabbitmq_peek', run_name='__main__')

    assert 'пусто' in capsys.readouterr().out


# ————— подставные —————


def _conf_file(tmp_path):
    path = tmp_path / 'rabbitmq_mgmt.json'
    path.write_text(json.dumps({'prod': CONF['prod']}), encoding='utf-8')
    return str(path)


def _capture(monkeypatch, results=((None, None),)):
    """Подмена rabbitmq_mgmt_request внутри peek: копит вызовы, ответы — по списку."""
    calls = []

    def fake(method, host, path, user, password, port, timeout=None, body=None, scheme='http'):
        calls.append({'method': method, 'host': host, 'path': path, 'port': port,
                      'body': body, 'scheme': scheme})
        return results[min(len(calls) - 1, len(results) - 1)]

    monkeypatch.setattr(peek, 'rabbitmq_mgmt_request', fake)
    return calls


class _Resp:
    def __init__(self, raw):
        self._raw = raw

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _urlopen(monkeypatch, payload):
    """Настоящий HTTP-слой до двойника urlopen: для прогонов через runpy (там код модуля свежий)."""
    seen = []

    def fake(request, timeout=None, context=None):
        seen.append(request)
        return _Resp(json.dumps(payload).encode('utf-8'))

    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    return seen
