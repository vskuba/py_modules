"""Тесты MCP streamable-HTTP клиента: handshake, SSE-разбор, формы ответа — без сети.

`urllib.request.urlopen` подменён сервером-подделкой: он раскладывает ушедшие
JSON-RPC-запросы (метод, id, заголовки) по журналу и отвечает тем, что положим
в таблицу «метод → тело». Сеть не открывается, адрес — заведомо несуществующий.
"""
import json
import sys
import urllib.request
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mcp_` спотыкается
# о соседний `mcp_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from mcp_.mcp_client import _body, mcp_client_call, mcp_client_tools

URL = 'https://mcp.invalid/mcp'
LIST_RESULT = {'tools': [{'name': 'echo', 'description': 'повтор'}]}


# ————— последовательность JSON-RPC —————

def test_tools_flow_is_initialize_notify_then_list(monkeypatch):
    """Порядок канона MCP: initialize → notifications/initialized → tools/list."""
    urlopen, log = _server({'tools/list': _json({'result': LIST_RESULT})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    got = mcp_client_tools(URL)

    assert [e['method'] for e in log] == ['initialize', 'notifications/initialized', 'tools/list']
    assert all(e['url'] == URL for e in log)
    assert log[0]['timeout'] == 20 and log[-1]['timeout'] == 30
    init = log[0]['payload']
    assert init['jsonrpc'] == '2.0' and init['id'] == 0
    assert init['params']['protocolVersion'] == '2025-06-18'
    assert 'id' not in log[1]['payload']  # уведомление без id — по спецификации
    assert log[-1]['payload'] == {'jsonrpc': '2.0', 'id': 1,
                                  'method': 'tools/list', 'params': {}}
    assert got == {'tools': [{'name': 'echo', 'description': 'повтор'}]}


def test_call_flow_sends_name_and_arguments(monkeypatch):
    """tools/call несёт {'name', 'arguments'} ровно как переданы."""
    urlopen, log = _server({'tools/call': _json({'result': {'content': [{'text': '{"ok": 1}'}]}})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    got = mcp_client_call(URL, 'do', {'a': 1, 'b': 'текст'})

    assert [e['method'] for e in log] == ['initialize', 'notifications/initialized', 'tools/call']
    assert log[-1]['payload']['params'] == {'name': 'do', 'arguments': {'a': 1, 'b': 'текст'}}
    assert got == {'ok': 1}


def test_session_id_appears_only_after_initialize(monkeypatch):
    """`Mcp-Session-Id` из ответа initialize обязан уехать во все последующие запросы."""
    urlopen, log = _server({'tools/list': _json({'result': LIST_RESULT})}, sid='sid-9')
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    mcp_client_tools(URL)

    assert 'mcp-session-id' not in log[0]['headers']
    assert all(e['headers']['mcp-session-id'] == 'sid-9' for e in log[1:])


def test_server_without_session_id_skips_notification(monkeypatch):
    """Сервер не выдал sid — уведомления нет и заголовка с пустым sid тоже нет."""
    urlopen, log = _server({'tools/list': _json({'result': LIST_RESULT})}, sid=None)
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    mcp_client_tools(URL)

    assert [e['method'] for e in log] == ['initialize', 'tools/list']
    assert all('mcp-session-id' not in e['headers'] for e in log)


def test_headers_reach_every_request(monkeypatch):
    """Заголовки вызывающего (ключ) и обязательные content-type/accept — на каждом запросе."""
    urlopen, log = _server({'tools/list': _json({'result': LIST_RESULT})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    mcp_client_tools(URL, headers={'authorization': 'Bearer k'})

    for e in log:
        assert e['headers']['authorization'] == 'Bearer k'
        assert e['headers']['content-type'] == 'application/json'
        assert 'text/event-stream' in e['headers']['accept']


# ————— разбор ответа —————

def test_sse_frames_parsed(monkeypatch):
    """SSE-ответ (`event:` + `data:`-строки) разворачивается в JSON-RPC как обычный."""
    body = 'event: message\ndata: ' + _json({'result': LIST_RESULT}) + '\n\n'
    urlopen, _ = _server({'tools/list': body})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    assert mcp_client_tools(URL) == {'tools': LIST_RESULT['tools']}


def test_plain_json_body_parsed(monkeypatch):
    """Сервер, не стесняющийся SSE, отвечает голым JSON — это тоже читается."""
    urlopen, _ = _server({'tools/list': _json({'result': LIST_RESULT})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    assert mcp_client_tools(URL) == {'tools': LIST_RESULT['tools']}


def test_tools_error_yields_empty_list(monkeypatch):
    """tools/list без result.tools (и при JSON-RPC-ошибке) — пустой список, не падение."""
    urlopen, _ = _server({'tools/list': _json({'error': {'code': -32601}})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    assert mcp_client_tools(URL) == {'tools': []}


def test_call_text_json_parsed_text_kept(monkeypatch):
    """Текст инструмента — JSON? отдаём разбор; нет? отдаём {'text': …} как есть."""
    for text, expected in (('{"ok": true}', {'ok': True}),
                           ('Missing API key', {'text': 'Missing API key'})):
        urlopen, _ = _server({'tools/call': _json(
            {'result': {'content': [{'type': 'text', 'text': text}]}})})
        monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

        assert mcp_client_call(URL, 't', {}) == expected, text


def test_call_skips_non_dict_content_items(monkeypatch):
    """Кусок контента не-словарём не роняет разбор — его просто нет."""
    urlopen, _ = _server({'tools/call': _json(
        {'result': {'content': ['мусорная строка', {'text': 'ok'}]}})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    assert mcp_client_call(URL, 't', {}) == {'text': 'ok'}


def test_call_is_error_truncated_to_400(monkeypatch):
    """isError — {'error': …} не длиннее 400 символов: дамп контента не затапливает caller'а."""
    result = {'isError': True, 'content': [{'text': 'x' * 2000}]}
    urlopen, _ = _server({'tools/call': _json({'result': result})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    got = mcp_client_call(URL, 't', {})

    assert got['error'] == str(result)[:400] and len(got['error']) == 400


@pytest.mark.xfail(strict=True, reason='BUG: JSON-RPC-ошибка сервера (верхнеуровневый ключ '
                                       'error) теряется: client возвращает {"text": ""} вместо '
                                       '{"error": …}, caller не отличит отказ от пустого ответа')
def test_call_reports_rpc_level_error(monkeypatch):
    """`{'error': {'code': -32601, …}}` обязан дойти до caller'а как {'error': …}."""
    urlopen, _ = _server({'tools/call': _json(
        {'error': {'code': -32601, 'message': 'Method not found'}})})
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    got = mcp_client_call(URL, 't', {})

    assert 'error' in got and 'text' not in got


# ————— разбор SSE-тела —————

def test_body_keeps_only_data_lines():
    """Из SSE-потока остаются только `data:`-строки, с префиксом и пробелами."""
    assert _body('event: message\ndata: {"a": 1}\n\ndata:{"b": 2}\n') == '{"a": 1}\n{"b": 2}'


def test_body_without_data_lines_returns_raw():
    """Ни одной `data:`-строки — это не SSE, отдаём тело как есть."""
    assert _body('{"jsonrpc": "2.0"}') == '{"jsonrpc": "2.0"}'


# ————— подставной сервер —————

def _json(payload) -> str:
    return json.dumps({'jsonrpc': '2.0', 'id': 1, **payload}, ensure_ascii=False)


class _Resp:
    def __init__(self, body='', headers=None):
        self._body = body.encode('utf-8') if isinstance(body, str) else body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _server(responses: dict, sid='sid-7'):
    """Двойник urlopen: запросы с их заголовками — в журнал, ответы — по таблице «метод → тело»."""
    log = []

    def fake(req, timeout=None):
        payload = json.loads(req.data.decode('utf-8')) if req.data else {}
        log.append({'url': req.full_url, 'method': payload.get('method'),
                    'payload': payload, 'timeout': timeout,
                    'headers': {k.lower(): v for k, v in req.headers.items()}})
        method = payload.get('method')
        if method == 'initialize':
            headers = {'mcp-session-id': sid} if sid else {}
            return _Resp(_json({'id': 0, 'result': {
                'protocolVersion': '2025-06-18', 'serverInfo': {'name': 'fake'}}}), headers)
        if method == 'notifications/initialized':
            return _Resp('')
        return _Resp(responses[method])

    return fake, log
