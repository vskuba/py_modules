"""Тесты shell-хода к контейнеру-браузеру: перенос кодов, адрес сессии, ожидание.

Сетя не нужна: `urlopen` подменён, ответы — словари и исключения. Проверяется
договор: чужой код ответа обязано оставаться текстом ошибки, адрес из `open` —
помниться до `close`, а `wait` — листать страницу, а не спать наугад.
"""
import base64
import io
import json
import urllib.error

import pytest

import browser_.browser_http as bh


class _Resp:
    def __init__(self, body=b'{}'):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, reason='Bad Request', body=b''):
    return urllib.error.HTTPError('http://browser:8000/x', code, reason, {},
                                 io.BytesIO(body))


class _Opener:
    """Замена `urlopen`: помнит запросы и таймауты, отвечает по скрипту."""

    def __init__(self, script):
        self.script = list(script)
        self.reqs = []
        self.timeouts = []

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        self.timeouts.append(timeout)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item

    # ————— разбор запомненного запроса —————

    def url(self, i=0):
        return self.reqs[i].full_url

    def payload(self, i=0):
        return json.loads(self.reqs[i].data)

    def method(self, i=0):
        return self.reqs[i].get_method()

    def header_value(self, name, i=0):
        wanted = name.lower()
        for key, value in self.reqs[i].headers.items():
            if key.lower() == wanted:
                return value
        return None


@pytest.fixture
def opener(monkeypatch):
    def _install(*script):
        fake = _Opener(script)
        monkeypatch.setattr(bh.urllib.request, 'urlopen', fake)
        return fake

    return _install


@pytest.fixture(autouse=True)
def clean_bases(monkeypatch):
    monkeypatch.setattr(bh, 'BROWSER_HTTP_BASES', {})
    monkeypatch.setattr(bh, 'BROWSER_HTTP_TOKEN', '')
    monkeypatch.setattr(bh, 'BROWSER_HTTP_URL', 'http://container:8000')


SESSION_OK = _Resp(json.dumps({'session': {'session_id': 'sid-1'}}).encode())


# ————— один запрос: тело, коды, доступность —————

def test_call_posts_json_and_parses_answer(opener):
    fake = opener(_Resp(b'{"ok": true}'))

    answer = bh.browser_http_call('POST', '/browser/session', {'name': 'cli'})

    assert answer == {'ok': True}
    assert fake.method() == 'POST' and fake.url() == 'http://browser:8000/browser/session'
    assert fake.payload() == {'name': 'cli'}


def test_call_get_without_payload_sends_no_body(opener):
    fake = opener(_Resp(b''))

    assert bh.browser_http_call('GET', '/browser/session/x') == {}
    assert fake.reqs[0].data is None, 'пустой ответ — пустой словарь, а не падение'


def test_call_token_header_appears_only_with_token(opener):
    fake = opener(_Resp(b'{}'))
    bh.browser_http_call('POST', '/x', {})

    assert fake.header_value('X-Browser-Token') is None

    bh.BROWSER_HTTP_TOKEN = 'sekrit'
    bh.browser_http_call('POST', '/x', {})

    assert fake.header_value('X-Browser-Token', 1) == 'sekrit'


def test_call_error_detail_survives_as_text(opener):
    detail = json.dumps({'detail': 'нет такой сессии: sid-9'}).encode()
    opener(_http_error(404, 'Not Found', detail))

    with pytest.raises(bh.BrowserHttpError) as boom:
        bh.browser_http_call('POST', '/browser/session/sid-9/goto', {})

    assert boom.value.code == 404
    assert boom.value.detail == 'нет такой сессии: sid-9'
    assert '404' in str(boom.value)


def test_call_error_without_json_body_falls_back_to_reason(opener):
    opener(_http_error(502, 'Bad Gateway', b'<html>nginx</html>'))

    with pytest.raises(bh.BrowserHttpError) as boom:
        bh.browser_http_call('POST', '/x')

    assert boom.value.code == 502 and boom.value.detail == 'Bad Gateway'


def test_call_unreachable_container_is_code_zero(opener):
    opener(urllib.error.URLError('connection refused'))

    with pytest.raises(bh.BrowserHttpError) as boom:
        bh.browser_http_call('POST', '/x')

    assert boom.value.code == 0
    assert 'контейнер-браузер недоступен' in boom.value.detail


# ————— сессия: адрес помнится до `close` —————

def test_open_remembers_its_container_address(opener):
    fake = opener(SESSION_OK, _Resp(b'{}'))

    sid = bh.browser_http_open('cli', base='http://localhost:9001')

    assert sid == 'sid-1' and bh.BROWSER_HTTP_BASES['sid-1'] == 'http://localhost:9001'

    bh.browser_http_read('sid-1')

    assert fake.url(1) == 'http://localhost:9001/browser/session/sid-1/read'


def test_open_sends_proxy_only_when_named(opener):
    fake = opener(SESSION_OK, SESSION_OK)

    bh.browser_http_open('cli')

    assert fake.payload() == {'name': 'cli'}

    bh.browser_http_open('cli', proxy='socks5://hop:1080')

    assert fake.payload(1) == {'name': 'cli', 'proxy': 'socks5://hop:1080'}


def test_close_forgets_the_session_even_when_it_was_gone(opener):
    bh.BROWSER_HTTP_BASES['sid-1'] = 'http://localhost:9001'
    fake = opener(_http_error(404, 'Not Found',
                              json.dumps({'detail': 'нет сессии'}).encode()))

    bh.browser_http_close('sid-1')

    assert fake.url() == 'http://localhost:9001/browser/session/sid-1'
    assert fake.method() == 'DELETE'
    assert 'sid-1' not in bh.BROWSER_HTTP_BASES


def test_close_raises_real_problems(opener):
    opener(_http_error(500, 'Server Error'))

    with pytest.raises(bh.BrowserHttpError):
        bh.browser_http_close('sid-1')

    assert 'sid-1' not in bh.BROWSER_HTTP_BASES, 'забыть сессию надо в любом случае'


def test_unknown_session_goes_to_default_address(opener):
    fake = opener(_Resp(b'{}'))

    bh.browser_http_goto('чужая', 'https://example.com')

    assert fake.url() == 'http://container:8000/browser/session/чужая/goto'
    assert fake.payload() == {'url': 'https://example.com', 'wait_until': 'load',
                              'timeout_ms': 60000}


# ————— переход и ожидание —————

def test_goto_timeout_scales_with_command_timeout(opener):
    """Транспорт ждёт дольше, чем команда: иначе обрыв соединения раньше ответа."""
    fake = opener(_Resp(b'{}'))

    bh.browser_http_goto('sid-1', 'https://example.com', wait_until='domcontentloaded',
                        timeout_ms=60000)

    assert fake.timeouts[0] == 60000 / 1000 + 30
    assert fake.payload()['wait_until'] == 'domcontentloaded'


@pytest.fixture
def answers(monkeypatch):
    """Подмена ответа `wait`: скрипт текстов по кругам."""

    def _install(texts):
        calls = []

        def fake_read(sid, selector=''):
            calls.append(sid)
            return {'text': texts[min(len(calls) - 1, len(texts) - 1)], 'url': 'u'}

        monkeypatch.setattr(bh, 'browser_http_read', fake_read)
        monkeypatch.setattr(bh.time, 'sleep', lambda s: None)
        return calls

    return _install


def test_wait_returns_the_moment_sign_appears(answers):
    calls = answers(['', 'ищемое слово'])

    page = bh.browser_http_wait('sid-1', 'слово', tries=10)

    assert page['text'] == 'ищемое слово'
    assert len(calls) == 2, 'дожидали признака — дальше не листаем'


def test_wait_gives_last_snapshot_after_exhausting_tries(answers):
    calls = answers(['пусто', 'почти', 'совсем готово'])

    page = bh.browser_http_wait('sid-1', 'признак', tries=3)

    assert page['text'] == 'совсем готово'
    assert len(calls) == 3, 'истощился — не ошибка, а последний снимок на решение'


def test_wait_tolerates_answer_without_text(monkeypatch):
    """Ответ мог прийти вообще без поля `text` — это пусто, а не сбой."""
    monkeypatch.setattr(bh.time, 'sleep', lambda s: None)
    monkeypatch.setattr(bh, 'browser_http_read', lambda sid, selector='': {'url': 'u'})

    page = bh.browser_http_wait('sid-1', 'признак', tries=2)

    assert page == {'url': 'u'}


# ————— кадр в файл —————

def test_capture_decodes_image_onto_disk(opener, tmp_path):
    opener(_Resp(json.dumps({'image': 'data:image/jpeg;base64,' +
                            base64.b64encode(b'JPEGDATA').decode()}).encode()))

    out = bh.browser_http_capture('sid-1', str(tmp_path / 'shot.jpg'))

    assert open(out, 'rb').read() == b'JPEGDATA'


def test_capture_bare_base64_without_prefix_also_lands(opener, tmp_path):
    opener(_Resp(json.dumps({'image': base64.b64encode(b'XY').decode()}).encode()))

    out = bh.browser_http_capture('sid-1', str(tmp_path / 'shot.jpg'))

    assert open(out, 'rb').read() == b'XY'


def test_capture_of_dead_target_lands_as_empty_file(opener, tmp_path):
    """⚠ Кадр не снялся — на диске пустой файл вместо отказа; приём такой."""
    opener(_Resp(json.dumps({'image': '', 'error': 'страница мертва'}).encode()))

    out = bh.browser_http_capture('sid-1', str(tmp_path / 'shot.jpg'))

    assert open(out, 'rb').read() == b''
