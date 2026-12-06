"""Тесты management-API клиента rabbitmq_: URL, basic-auth, тело, разбор ответов — офлайн.

`urllib.request.urlopen` подменён двойником: проверяется то, что видно по готовому
Request (адрес, заголовки, JSON-тело) и по развилкам разбора ответа; живой брокер
и сеть не нужны вовсе.
"""
import base64
import io
import json
import urllib.error
import urllib.parse
import urllib.request

import rabbitmq_.rabbitmq_ as mod


# ————— сборка запроса —————


def test_request_url_method_and_timeout(monkeypatch):
    """Ведущий слэш у path снимается, метод верхним регистром, timeout уходит в urlopen."""
    seen = _urlopen(monkeypatch)

    parsed, err = mod.rabbitmq_mgmt_request('get', 'rb', '/queues')

    assert (parsed, err) == ({}, None)
    req, timeout, context = seen[0]
    assert req.full_url == 'http://rb:15672/api/queues'
    assert req.get_method() == 'GET'
    assert timeout == mod.RABBITMQ_MGMT_TIMEOUT and context is None


def test_https_scheme_disables_tls_check(monkeypatch):
    """Облачная консоль: scheme='https' — контекст без проверки серта, иначе внутренний CA блокирует."""
    seen = _urlopen(monkeypatch)

    mod.rabbitmq_mgmt_request('GET', 'rb.ipay.com', 'overview', port=443, scheme='https')

    req, _, context = seen[0]
    assert req.full_url == 'https://rb.ipay.com:443/api/overview'
    assert context is not None


def _header(req, name):
    """Заголовок Request без зависимости от регистра: urllib правит его по-своему."""
    return {k.lower(): v for k, v in req.headers.items()}.get(name.lower())


def test_basic_auth_header_is_base64_pair(monkeypatch):
    """Basic-auth из переданных кредов — не из .env и не гостем, когда креды названы."""
    seen = _urlopen(monkeypatch)

    mod.rabbitmq_mgmt_request('GET', 'rb', 'overview', user='admin', password='p/c')

    assert _header(seen[0][0], 'Authorization') == 'Basic ' + \
        base64.b64encode(b'admin:p/c').decode('ascii')


def test_accept_wildcard_saves_delete_from_406(monkeypatch):
    """`Accept: */*` обязателен: с application/json purge (DELETE 204) давал 406 на прод-DLQ."""
    seen = _urlopen(monkeypatch)

    mod.rabbitmq_mgmt_request('DELETE', 'rb', 'queues/%2F/dlq/contents')

    req = seen[0][0]
    assert _header(req, 'Accept') == '*/*'
    assert _header(req, 'User-Agent') == mod.RABBITMQ_MGMT_USER_AGENT


def test_body_json_utf8_and_content_type(monkeypatch):
    """Тело — JSON в utf-8 без \\uXXXX (кириллица в сообщении живая), с Content-Type."""
    seen = _urlopen(monkeypatch)
    body = {'text': 'тест', 'n': 1}

    mod.rabbitmq_mgmt_request('POST', 'rb', 'api-noop', body=body)

    req = seen[0][0]
    assert req.data == json.dumps(body, ensure_ascii=False).encode('utf-8')
    assert _header(req, 'Content-Type') == 'application/json;charset=utf-8'


def test_no_body_means_no_data_no_content_type(monkeypatch):
    seen = _urlopen(monkeypatch)

    mod.rabbitmq_mgmt_request('GET', 'rb', 'overview')

    req = seen[0][0]
    assert req.data is None and _header(req, 'Content-Type') is None


# ————— разбор ответа —————


def test_json_answer_parsed_as_is(monkeypatch):
    """Dict и list из API возвращаются как есть — разбор не «упаковывает» ответ."""
    _urlopen(monkeypatch, payload=b'[{"name": "q1"}]')
    assert mod.rabbitmq_mgmt_get('rb', 'queues') == ([{'name': 'q1'}], None)


def test_empty_answer_is_none_without_error(monkeypatch):
    """204/пустое тело (purge, declare) — (None, None): успех без текста."""
    _urlopen(monkeypatch, payload=b'   ')
    assert mod.rabbitmq_mgmt_get('rb', 'x') == (None, None)


def test_non_json_answer_passes_through_as_text(monkeypatch):
    """Не-json (aliveness 'OK') — строкой наружу, а не ошибкой разбора."""
    _urlopen(monkeypatch, payload=b'OK')
    assert mod.rabbitmq_mgmt_get('rb', 'aliveness-test') == ('OK', None)


def test_http_error_truncates_body_at_240(monkeypatch):
    """Ошибка HTTP: метод, адрес, код и тело не длиннее 240 байт — дамп лога не затапливает."""
    url = 'http://rb:15672/api/queues'
    _urlopen(monkeypatch, raises=urllib.error.HTTPError(
        url, 404, 'Not Found', {}, io.BytesIO(b'E' * 300)))

    parsed, err = mod.rabbitmq_mgmt_request('GET', 'rb', 'queues')

    assert parsed is None and 'GET ' + url + ' -> HTTP 404' in err
    assert 'E' * 240 in err and 'E' * 241 not in err


def test_unreachable_host_names_reason(monkeypatch):
    _urlopen(monkeypatch, raises=urllib.error.URLError('Connection refused'))

    parsed, err = mod.rabbitmq_mgmt_request('GET', 'rb', 'overview')

    assert parsed is None and 'не достать' in err and 'Connection refused' in err


def test_connection_reset_reported_as_disconnect(monkeypatch):
    _urlopen(monkeypatch, raises=ConnectionResetError(104, 'reset by peer'))

    parsed, err = mod.rabbitmq_mgmt_request('GET', 'rb', 'overview')

    assert parsed is None and 'обрыв коннекта' in err


# ————— rabbitmq_mgmt_get —————


def test_mgmt_get_maps_to_get_request(monkeypatch):
    """Обёртка — только GET: путь и scheme проходят без правок, тело отсутствует."""
    calls = _capture(monkeypatch)

    mod.rabbitmq_mgmt_get('h', 'aliveness/test/%2F/pay', user='u', password='p',
                          port=443, scheme='https')

    assert calls[0]['method'] == 'GET' and calls[0]['body'] is None
    assert calls[0]['path'] == 'aliveness/test/%2F/pay'
    assert calls[0]['scheme'] == 'https' and calls[0]['port'] == 443


# ————— publish —————


def test_publish_requires_routing_key(monkeypatch):
    """Пустой routing_key — отказ до всякого запроса: publish в '' — это publish в никуда."""
    calls = _capture(monkeypatch)

    parsed, err = mod.rabbitmq_queue_publish('rb', 'pg', '')

    assert parsed is None and 'routing_key' in err and calls == []


def test_publish_default_vhost_encoded_in_path(monkeypatch):
    """Пустой vhost — это '/'; в URL он обязан приехать %2F, иначе путь двоится."""
    calls = _capture(monkeypatch)

    mod.rabbitmq_queue_publish('rb', '', 'orders')

    assert calls[0]['method'] == 'POST'
    assert calls[0]['path'] == 'queues/%2F/orders/publish'
    assert calls[0]['body']['vhost'] == '/'


def test_publish_routing_key_is_quoted(monkeypatch):
    """Ключ с '/' — часть пути, экранируется, а не разъезжается на сегменты."""
    calls = _capture(monkeypatch)

    mod.rabbitmq_queue_publish('rb', 'pg', 'a/b')

    assert calls[0]['path'] == 'queues/pg/a%2Fb/publish'


def test_publish_dict_body_serialized_str_body_as_is(monkeypatch):
    """dict — JSON-телом (ensure_ascii=False), строка — как есть; encoding всегда string."""
    calls = _capture(monkeypatch)

    mod.rabbitmq_queue_publish('rb', 'pg', 'q', body={'text': 'тест'})
    mod.rabbitmq_queue_publish('rb', 'pg', 'q', body='raw')

    assert calls[0]['body']['payload'] == json.dumps({'text': 'тест'}, ensure_ascii=False)
    assert calls[1]['body']['payload'] == 'raw'
    assert all(c['body']['payload_encoding'] == 'string' for c in calls)


def test_publish_properties_defaults_and_merge_order(monkeypatch):
    """delivery_mode=2 по умолчанию; properties поверх дефолтов, message_properties — поверх properties."""
    calls = _capture(monkeypatch)

    mod.rabbitmq_queue_publish('rb', 'pg', 'q')
    mod.rabbitmq_queue_publish('rb', 'pg', 'q', properties={'delivery_mode': 1, 'priority': 5},
                               message_properties={'delivery_mode': 7})

    assert calls[0]['body']['properties']['delivery_mode'] == 2
    merged = calls[1]['body']['properties']
    assert merged['delivery_mode'] == 7 and merged['priority'] == 5


def test_publish_exchange_added_only_when_set(monkeypatch):
    calls = _capture(monkeypatch)

    mod.rabbitmq_queue_publish('rb', 'pg', 'q')
    mod.rabbitmq_queue_publish('rb', 'pg', 'q', exchange='events')

    assert 'exchange' not in calls[0]['body']
    assert calls[1]['body']['exchange'] == 'events'


def test_publish_result_passes_through(monkeypatch):
    """Ответ и ошибка management-API отдаются вызывающему без переразбора."""
    calls = _capture(monkeypatch, results=[({'r': 1}, None), (None, 'boom')])

    assert mod.rabbitmq_queue_publish('rb', 'pg', 'q') == ({'r': 1}, None)
    assert mod.rabbitmq_queue_publish('rb', 'pg', 'q') == (None, 'boom')
    assert len(calls) == 2


# ————— declare —————


def test_declare_requires_queue(monkeypatch):
    calls = _capture(monkeypatch)

    assert mod.rabbitmq_queue_declare('rb', 'pg', '') == (None, 'нужен queue (имя очереди)')
    assert calls == []


def test_declare_path_carries_durable_args_autodelete(monkeypatch):
    """arguments едут JSON-сегментом пути, durable — query, auto-delete только когда включён."""
    calls = _capture(monkeypatch)
    args = {'x-delayed-type': 'delayed'}

    mod.rabbitmq_queue_declare('rb', 'pg', 'slow', arguments=args)
    mod.rabbitmq_queue_declare('rb', 'pg', 'tmp', durable=False, auto_delete=True)

    seg = urllib.parse.quote(json.dumps(args), safe='')
    assert calls[0]['path'] == f'queues/pg/slow/{seg}?durable=true'
    assert calls[1]['path'] == 'queues/pg/tmp?durable=false&auto-delete=true'
    assert calls[0]['method'] == 'PUT' and calls[0]['body'] == {}


def test_declare_result_is_flag(monkeypatch):
    calls = _capture(monkeypatch, results=[(None, None), (None, 'boom')])

    assert mod.rabbitmq_queue_declare('rb', '', 'q') == (True, None)
    assert mod.rabbitmq_queue_declare('rb', '', 'q') == (False, 'boom')


# ————— purge / depth —————


def test_purge_requires_queue(monkeypatch):
    calls = _capture(monkeypatch)

    assert mod.rabbitmq_queue_purge('rb', 'pg', '') == (False, 'нужен queue (имя очереди)')
    assert calls == []


def test_purge_deletes_contents_with_scheme(monkeypatch):
    """Purge — DELETE .../contents; scheme (облако — https) доходит до запроса."""
    calls = _capture(monkeypatch, results=[(None, None), (None, 'boom')])

    assert mod.rabbitmq_queue_purge('rb', '', 'dlq', scheme='https') == (True, None)
    assert mod.rabbitmq_queue_purge('rb', '', 'dlq') == (False, 'boom')

    assert calls[0]['method'] == 'DELETE' and calls[0]['scheme'] == 'https'
    assert calls[0]['path'] == 'queues/%2F/dlq/contents'


def test_depth_requires_queue(monkeypatch):
    calls = _capture(monkeypatch)

    assert mod.rabbitmq_queue_depth('rb', 'pg', '') == (None, 'нужен queue (имя очереди)')
    assert calls == []


def test_depth_picks_counter_fields(monkeypatch):
    """Из ответа очереди забираются только счётчики — лишний жир (node, policy) наружу не едет."""
    calls = _capture(monkeypatch, results=[({'name': 'q', 'policy': 'ha', 'messages': 3,
                                            'messages_ready': 2,
                                            'messages_unacknowledged': 1, 'consumers': 0,
                                            'consumer_details': [], 'state': 'running',
                                            'message_stats': {}}, None)])

    got, err = mod.rabbitmq_queue_depth('rb', 'pg', 'q')

    assert err is None and got == {'messages': 3, 'messages_ready': 2,
                                   'messages_unacknowledged': 1, 'consumers': 0,
                                   'consumer_details': [], 'state': 'running'}
    assert calls[0]['path'] == 'queues/pg/q'


def test_depth_rejects_non_queue_answer(monkeypatch):
    """Ответ без message_stats — это не очередь (404 мог отдать html), вызывающий должен видеть подмену."""
    _capture(monkeypatch, results=[('<html>404</html>', None)])

    got, err = mod.rabbitmq_queue_depth('rb', 'pg', 'q')

    assert got is None and 'не очередью' in err


def test_depth_passes_error(monkeypatch):
    _capture(monkeypatch, results=[(None, 'boom')])

    assert mod.rabbitmq_queue_depth('rb', 'pg', 'q') == (None, 'boom')


# ————— vhost_create —————


def test_vhost_create_requires_vhost(monkeypatch):
    calls = _capture(monkeypatch)

    assert mod.rabbitmq_vhost_create('rb', '') == (False, 'нужен vhost (имя создаваемого vhost)')
    assert calls == []


def test_vhost_create_grants_full_permissions(monkeypatch):
    """Два PUT: сам vhost, затем permissions с .* — без второго vhost бесполезен."""
    calls = _capture(monkeypatch)

    assert mod.rabbitmq_vhost_create('rb', 'payment_gateway') == (True, None)

    assert [c['path'] for c in calls] == ['vhosts/payment_gateway',
                                          'permissions/payment_gateway/guest']
    assert calls[1]['body']['permissions'] == {'configure': '.*', 'write': '.*', 'read': '.*'}
    assert calls[1]['body']['vhost'] == 'payment_gateway'


def test_vhost_create_stops_when_vhost_put_fails(monkeypatch):
    calls = _capture(monkeypatch, results=[(None, 'boom'), ({}, None)])

    assert mod.rabbitmq_vhost_create('rb', 'v') == (False, 'boom')
    assert len(calls) == 1  # permissions за сорванным vhost не отправляется


# ————— подставные —————


class _Resp:
    def __init__(self, raw):
        self._raw = raw

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _urlopen(monkeypatch, payload=b'{}', raises=None):
    """Подмена urlopen: копит (request, timeout, context); payload/raises — ответ «сервера»."""
    seen = []

    def fake(request, timeout=None, context=None):
        seen.append((request, timeout, context))
        if raises is not None:
            raise raises
        return _Resp(payload)

    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    return seen


def _capture(monkeypatch, results=((None, None),)):
    """Подмена rabbitmq_mgmt_request: копит вызовы, ответы — по списку results (последний повторяется)."""
    calls = []

    def fake(method, host, path, user, password, port, timeout, body=None, scheme='http'):
        calls.append({'method': method, 'host': host, 'path': path, 'user': user,
                      'password': password, 'port': port, 'body': body, 'scheme': scheme})
        return results[min(len(calls) - 1, len(results) - 1)]

    monkeypatch.setattr(mod, 'rabbitmq_mgmt_request', fake)
    return calls
