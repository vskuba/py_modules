"""Тесты `http_graphql`: тело через json.dumps, ошибки сервера — значение, а не исключение (без сети)."""
import io
import json
import urllib.error
import urllib.request

import pytest

import http_.http_graphql as gql


class _Resp:
    """Ответ urlopen: тело битами, контекстный менеджер как у настоящего."""

    def __init__(self, payload):
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(payload, code=500):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return urllib.error.HTTPError('https://q.test/graphql', code, 'fail', None, io.BytesIO(raw))


@pytest.fixture
def fake(monkeypatch):
    """factory(*replies): по очереди отдаёт ответы или бросает ошибки; возвращает список запросов."""
    def start(*replies):
        sent, state = [], [0]

        def urlopen(req, timeout=None):
            sent.append(req)
            state[0] += 1
            reply = replies[min(state[0] - 1, len(replies) - 1)]
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
        return sent

    return start


QUERY = 'query { pipeline(id: "x") { "name" name } }'


def test_body_is_json_and_quotes_survive(fake):
    """Тело собирает json.dumps: кавычки запроса доезжают целыми, шелл не нужен."""
    sent = fake(_Resp({'data': {'ok': 1}}))
    gql.http_graphql_post('https://q.test/graphql', QUERY)
    assert json.loads(sent[0].data.decode()) == {'query': QUERY}   # без variables не прирезано


def test_variables_go_into_body(fake):
    sent = fake(_Resp({'data': 1}))
    gql.http_graphql_post('https://q.test/graphql', 'q', variables={'n': 5})
    assert json.loads(sent[0].data.decode()) == {'query': 'q', 'variables': {'n': 5}}


def test_headers_content_type_plus_custom(fake):
    sent = fake(_Resp({'data': 1}))
    gql.http_graphql_post('https://q.test/graphql', 'q', headers={'Authorization': 'Bearer t'})
    req = sent[0]
    assert req.get_header('Content-type') == 'application/json'
    assert req.get_header('Authorization') == 'Bearer t'


def test_clean_answer_has_empty_errors(fake):
    fake(_Resp({'data': {'a': 1}}))
    got = gql.http_graphql_post('https://q.test/graphql', 'q')
    assert got['data'] == {'a': 1}
    assert got['errors'] == []                    # чисто — пустой список, не отсутствие ключа
    assert json.loads(got['raw']) == {'data': {'a': 1}}


def test_server_errors_are_value_not_exception(fake):
    """Зонд схемы (`Cannot query field`) — рабочий ответ, traceback тут мешает."""
    fake(_http_error({'errors': [{'message': 'Cannot query field "x"'}], 'data': None}))
    got = gql.http_graphql_post('https://q.test/graphql', 'q')
    assert got['errors'][0]['message'].startswith('Cannot query field')
    assert got['data'] is None


def test_http_error_without_graphql_errors_raises(fake):
    fake(_http_error({'detail': 'gateway down'}, code=502))
    with pytest.raises(ValueError, match='HTTP 502'):
        gql.http_graphql_post('https://q.test/graphql', 'q')


def test_http_error_plain_text_raises(fake):
    fake(_http_error(b'<html>500</html>', code=500))
    with pytest.raises(ValueError, match='HTTP 500'):
        gql.http_graphql_post('https://q.test/graphql', 'q')


def test_unreachable_endpoint_raises_value(fake):
    fake(urllib.error.URLError('no route'))
    with pytest.raises(ValueError, match='недоступен'):
        gql.http_graphql_post('https://q.test/graphql', 'q')


def test_answer_not_json_raises(fake):
    fake(_Resp(b'not json at all'))
    with pytest.raises(ValueError, match='не JSON'):
        gql.http_graphql_post('https://q.test/graphql', 'q')


# ————— CLI —————

def test_cli_prints_data_on_success(fake, capsys):
    fake(_Resp({'data': 1}))
    gql._cli(['https://q.test/graphql', 'q', '-H', 'X-Key: abc', '--vars', '{"n": 1}'])
    assert json.loads(capsys.readouterr().out) == 1     # наружу только data


def test_cli_errors_exit_4(fake, capsys):
    fake(_http_error({'errors': [{'message': 'bad field'}]}))
    with pytest.raises(SystemExit) as e:
        gql._cli(['https://q.test/graphql', 'q'])
    assert e.value.code == 4
    assert 'ОШИБКИ' in capsys.readouterr().out
