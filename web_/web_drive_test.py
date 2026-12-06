"""Тесты CDP-обвязки `web_drive`: разбор событий, ожидание документа, прогон — офлайн.

Chrome не запускается: `subprocess.Popen`, транспорт `adb_ws_*` и DevTools-цель
подменены; сеть (`urllib.request.urlopen`) тоже кукла. Проверяются решения, а
не вызовы мок: что попало в консоль, когда вкладка считается загруженной, чем
пахает ошибка CDP, и из чего собирается JS-обёртка прогона.
"""
import base64
import json
import socket

import pytest

from web_ import web_drive


class _Resp:
    """Ответ urllib: контекстный менеджер с .read()."""

    def __init__(self, payload: bytes):
        self._p = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._p


# ————— разбор DevTools-событий —————

def test_console_api_joins_args_and_keeps_level():
    """console.log('a', obj): значения и описания через пробел, уровень — из события."""
    con = []
    web_drive._record({'method': 'Runtime.consoleAPICalled', 'params': {
        'type': 'warning',
        'args': [{'value': 'a'}, {'description': 'Object'}]}}, con)
    assert con == [{'level': 'warning', 'text': 'a Object'}]


def test_page_error_gets_where_and_line_one_based(monkeypatch):
    """Падение страницы: level page-error, `where` url:строка, CDP-нумерация +1."""
    con = []
    monkeypatch.setattr(web_drive, '_snippet', lambda url, line: 'broken line')
    web_drive._record({'method': 'Runtime.exceptionThrown', 'params': {
        'exceptionDetails': {'url': 'http://h/a.js', 'lineNumber': 4,
                             'exception': {'description': 'TypeError x'}}}}, con)
    assert con[0]['level'] == 'page-error'
    assert con[0]['where'] == 'http://h/a.js:5'
    assert con[0]['text'] == 'TypeError x' and con[0]['chunk'] == 'broken line'


def test_log_entry_info_ignored_error_kept():
    """Log.entryAdded: info — шум, мимо; error — в консоль с адресом."""
    con = []
    web_drive._record({'method': 'Log.entryAdded', 'params': {
        'entry': {'level': 'info', 'text': 'meh'}}}, con)
    web_drive._record({'method': 'Log.entryAdded', 'params': {
        'entry': {'level': 'error', 'text': 'CORS', 'url': 'http://h/a.js',
                  'lineNumber': 9}}}, con)
    assert con == [{'level': 'error', 'text': 'CORS', 'where': 'http://h/a.js:10'}]


def test_snippet_picks_line_or_gives_up_silently(monkeypatch):
    """Кусок исходника по номеру строки; сеть не ответила — пусто, не исключение."""
    def fake(url, timeout=3):
        return _Resp(b'one\ntwo\nthree\n')
    monkeypatch.setattr('urllib.request.urlopen', fake)
    assert web_drive._snippet('http://h/a.js', 1) == 'two'

    def dead(url, timeout=3):
        raise OSError('no route')
    monkeypatch.setattr('urllib.request.urlopen', dead)
    assert web_drive._snippet('http://h/a.js', 0) == ''


# ————— адресация и ожидание —————

def test_page_target_picks_our_page_among_blank(monkeypatch):
    """Среди about:blank и служебных целей берётся page-type с нашим URL."""
    pages = [{'type': 'page', 'url': 'about:blank', 'webSocketDebuggerUrl': 'ws://b'},
             {'type': 'other', 'url': 'http://h/p', 'webSocketDebuggerUrl': 'ws://o'},
             {'type': 'page', 'url': 'http://h/p', 'webSocketDebuggerUrl': 'ws://yes'}]
    monkeypatch.setattr('urllib.request.urlopen',
                        lambda *a, **kw: _Resp(json.dumps(pages).encode()))
    assert web_drive._page_target(9222, 'http://h/p') == 'ws://yes'


def test_wait_document_accepts_redirect_and_state(monkeypatch):
    """about:blank — ждём; редирект на /login?next= с readyState — законная загрузка."""
    seen = ['about:blank|loading', 'http://h/login?next=%2Fp|interactive']
    calls = []

    def fake_cdp(sock, msg_id, method, params, console, timeout=15.0):
        calls.append(1)
        return {'result': {'value': seen[min(len(calls) - 1, len(seen) - 1)]}}
    monkeypatch.setattr(web_drive, '_cdp', fake_cdp)
    monkeypatch.setattr(web_drive.time, 'sleep', lambda s: None)
    web_drive._wait_document(None, 'http://h/p', [])
    assert len(calls) == 2


def test_wait_document_timeout_is_not_fatal(monkeypatch):
    """Страница так и осталась about:blank — выход без исключения (пусть скрипт скажет)."""
    clock = iter([0.0] + [i for i in range(0, 300)])

    def fake_cdp(sock, msg_id, method, params, console, timeout=15.0):
        return {'result': {'value': 'about:blank|loading'}}
    monkeypatch.setattr(web_drive, '_cdp', fake_cdp)
    monkeypatch.setattr(web_drive.time, 'sleep', lambda s: None)
    monkeypatch.setattr(web_drive.time, 'monotonic', lambda: next(clock))
    web_drive._wait_document(None, 'http://h/p', [])


# ————— один CDP-вызов —————

class _Sock:
    def settimeout(self, t):
        pass

    def close(self):
        pass


def test_cdp_returns_result_records_events_and_raises_on_error(monkeypatch):
    """Между запросом события идут в консоль; error-ответ — RuntimeError словами."""
    inbox = [json.dumps({'method': 'Runtime.consoleAPICalled',
                         'params': {'type': 'log', 'args': [{'value': 'hi'}]}}),
             json.dumps({'id': 1, 'result': {'ok': 1}})]
    monkeypatch.setattr(web_drive, 'adb_ws_send', lambda s, p: None)
    monkeypatch.setattr(web_drive, 'adb_ws_recv', lambda s: inbox.pop(0))
    monkeypatch.setattr(web_drive, '_drain', lambda s, con: None)
    con = []
    assert web_drive._cdp(_Sock(), 1, 'Runtime.enable', {}, con) == {'ok': 1}
    assert con == [{'level': 'log', 'text': 'hi'}]

    monkeypatch.setattr(web_drive, 'adb_ws_recv',
                        lambda s: json.dumps({'id': 1, 'error': {'message': 'no such method'}}))
    with pytest.raises(RuntimeError, match='no such method'):
        web_drive._cdp(_Sock(), 1, 'Bad.method', {}, [])


def test_cdp_timeout_words_name_method_and_budget(monkeypatch):
    """Молчаливый DevTools — RuntimeError с именем метода, а не виснет."""
    def timeout(sock):
        raise socket.timeout()
    monkeypatch.setattr(web_drive, 'adb_ws_send', lambda s, p: None)
    monkeypatch.setattr(web_drive, 'adb_ws_recv', timeout)
    with pytest.raises(RuntimeError, match='Runtime.enable'):
        web_drive._cdp(_Sock(), 1, 'Runtime.enable', {}, [], timeout=0.05)


# ————— прогон целиком —————

class _Proc:
    def __init__(self, log):
        self.log = log

    def poll(self):
        return 0 if 'term' in self.log else None

    def terminate(self):
        self.log.append('term')

    def wait(self, timeout=0):
        return 0

    def kill(self):
        self.log.append('kill')


def _fake_drive(monkeypatch, tmp_path, answers):
    """Каркас `_drive` без хрома: профиль в tmp_path, транспорт и цели — куклы."""
    argvs, calls = [], {}
    monkeypatch.setattr(web_drive, 'web_shot_browser', lambda: '/bin/chrome')
    monkeypatch.setattr(web_drive, 'web_shot_argv', lambda b, size=None: ['chrome'])
    profile = tmp_path / 'profile'
    profile.mkdir(exist_ok=True)
    monkeypatch.setattr(web_drive.tempfile, 'mkdtemp',
                        lambda **kw: str(profile))

    log = []
    monkeypatch.setattr(web_drive.subprocess, 'Popen',
                        lambda argv, **kw: argvs.append(argv) or _Proc(log))
    monkeypatch.setattr(web_drive, '_wait_port', lambda p: 9222)
    monkeypatch.setattr(web_drive, '_page_target',
                        lambda port, url: 'ws://target')
    monkeypatch.setattr(web_drive, 'adb_ws_open', lambda url: _Sock())

    def fake_cdp(sock, msg_id, method, params, console, timeout=15.0):
        expr = params.get('expression', '')
        if 'location.href' in expr:
            return {'result': {'value': 'http://h/p|complete'}}
        if method == 'Runtime.evaluate' and 'localStorage' in expr:
            calls['storage'] = expr
            return {'result': {'value': 'v1'}}
        if method == 'Runtime.evaluate':
            calls['eval'] = expr
            return answers['eval']
        if method == 'Page.captureScreenshot':
            return {'data': base64.b64encode(b'IMG').decode()}
        return {}
    monkeypatch.setattr(web_drive, '_cdp', fake_cdp)
    return argvs, calls


def test_eval_refuses_missing_page_and_url_goes_straight(monkeypatch, tmp_path):
    """Локального файла нет — FileNotFoundError; URL идёт в прогон без раздачи."""
    monkeypatch.setattr(web_drive, 'web_shot_browser', lambda: '/bin/chrome')
    with pytest.raises(FileNotFoundError):
        web_drive.web_drive_eval(str(tmp_path / 'nope.html'), 'return 1')

    seen = []
    monkeypatch.setattr(web_drive, '_drive',
                        lambda browser, url, *a, **kw: seen.append(url))
    web_drive.web_drive_eval('https://site.example/x', 'return 1')
    assert seen == ['https://site.example/x']


def test_local_page_is_served_from_its_directory(monkeypatch, tmp_path):
    """Локальный HTML едет в прогон как `раздача/имя.html`, не file://."""
    from contextlib import contextmanager

    @contextmanager
    def serve(directory, port=0):
        assert directory == str(tmp_path)
        yield 'http://127.0.0.1:8123'
    monkeypatch.setattr(web_drive, 'web_shot_serve', serve)
    monkeypatch.setattr(web_drive, 'web_shot_browser', lambda: '/bin/chrome')
    seen = []
    monkeypatch.setattr(web_drive, '_drive',
                        lambda browser, url, *a, **kw: seen.append(url))
    page = tmp_path / 'p.html'
    page.write_text('<html></html>', encoding='utf-8')
    web_drive.web_drive_eval(str(page), 'return 1')
    assert seen == ['http://127.0.0.1:8123/p.html']


def test_drive_runs_wrapper_collects_storage_and_shot(monkeypatch, tmp_path):
    """Прогон: обёртка с wait_ms, значение, localStorage строкой, PNG на диск."""
    shot = tmp_path / 'shot.png'
    argvs, calls = _fake_drive(monkeypatch, tmp_path,
                               {'eval': {'result': {'value': 42}}})

    res = web_drive._drive('/bin/chrome', 'http://h/p', 'return 1 + 1',
                           3000, 'k', str(shot), (100, 200))

    assert res['value'] == 42 and res['storage'] == {'k': 'v1'}
    assert shot.read_bytes() == b'IMG'
    js = calls['eval']
    assert 'return 1 + 1' in js and '3000' in js
    assert '__USER__' not in js and '__WAIT__' not in js
    assert 'localStorage.getItem("k")' in calls['storage']
    assert '--remote-debugging-port=0' in ' '.join(argvs[0])


def test_drive_wrapper_exception_raises_runtime(monkeypatch, tmp_path):
    """Упала сама обёртка — RuntimeError с описанием, не молчаливый None."""
    argvs, calls = _fake_drive(monkeypatch, tmp_path,
                               {'eval': {'exceptionDetails':
                                         {'exception': {'description': 'boom'}}}})
    with pytest.raises(RuntimeError, match='boom'):
        web_drive._drive('/bin/chrome', 'http://h/p', 'return 1',
                         1000, (), '', (100, 200))
