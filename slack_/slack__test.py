"""Тесты slack_ (RPC-клиент, хранилище токенов, чтение профиля) — офлайн.

Сеть подменяется на уровне build_opener, профили браузера — каталоги и sqlite в tmp_path.
Два бага отмечены xfail: скан BLOB'ов localStorage (str-регексп по bytes) и поиск
каталога localStorage дефолтным host — тексты причин в маркерах.
"""
import gzip
import http.client
import io
import json
import os
import sqlite3
import stat
import urllib.error
import urllib.parse
import urllib.request
import zlib

import pytest

import slack_.slack_ as slack
import sqllite3.sqllite3_ as sqllite3_mod
from slack_.slack_ import (
    _slack_decode_body,
    _slack_ls_db_path,
    _slack_parse_payload,
    _slack_scan_blob,
    slack_api_call,
    slack_extract_cookie,
    slack_extract_tokens,
    slack_token_load,
    slack_token_prefix,
    slack_token_save,
)

XOX = 'xoxc-2527843389306-3567131571341-abcdef0123456789abcdef01'


# ————— префикс секрета —————

def test_token_prefix_caps_and_tolerates_junk():
    assert slack_token_prefix('xoxc-1234567890abcdef') == 'xoxc-12345'
    assert slack_token_prefix('short') == 'short'
    assert slack_token_prefix('xoxc-1234567890', length=4) == 'xoxc'
    assert slack_token_prefix(None) == ''
    assert slack_token_prefix(12345) == ''


# ————— файл токенов (0600) —————

def test_token_save_writes_sorted_pairs_and_locks_modes(tmp_path):
    path, err = slack_token_save({'xoxc': XOX, 'd': 'DVAL'}, str(tmp_path / 'box'))
    assert err is None and path == str(tmp_path / 'box' / 'tokens')
    assert open(path).read() == f'd=DVAL\nxoxc={XOX}\n'
    assert stat.S_IMODE(os.stat(path).st_mode) & 0o077 == 0, 'файл не 0600'
    assert stat.S_IMODE(os.stat(tmp_path / 'box').st_mode) & 0o077 == 0, 'каталог не 0700'


def test_token_save_rejects_empty_or_non_string_values(tmp_path):
    assert slack_token_save({}, str(tmp_path / 'box')) == (None, 'пустой набор токенов')
    _path, err = slack_token_save({'b': 5, 'xoxc': '', 'd': 'ok'}, str(tmp_path / 'box'))
    assert 'b, xoxc' in err and 'x' not in str(_path)


def test_token_save_does_not_clobber_without_force(tmp_path):
    box = str(tmp_path / 'box')
    assert slack_token_save({'d': '1'}, box)[1] is None
    path, err = slack_token_save({'d': '2'}, box)
    assert path is None and 'force' in err
    assert slack_token_save({'d': '2'}, box, force=True)[1] is None
    assert slack_token_load(box)[0] == {'d': '2'}


def test_token_save_then_load_roundtrip(tmp_path):
    tokens = {'xoxc': XOX, 'd': 'd=1577-abc', 'ss': 'ss-1.2.3'}
    assert slack_token_save(tokens, str(tmp_path / 'box'))[1] is None
    assert slack_token_load(str(tmp_path / 'box')) == (tokens, None)


def test_token_load_keeps_values_and_drops_strangers(tmp_path):
    box = tmp_path / 'box'
    box.mkdir()
    (box / 'tokens').write_text('d=1584=5\njunk line\nother=zzz\nxoxc=xoxc-abc\n')
    assert slack_token_load(str(box)) == ({'d': '1584=5', 'xoxc': 'xoxc-abc'}, None)


def test_token_load_missing_file_and_empty_file(tmp_path):
    assert 'нет файла токенов' in slack_token_load(str(tmp_path / 'none'))[1]
    box = tmp_path / 'box'
    box.mkdir()
    (box / 'tokens').write_text('просто текст\n')
    assert 'нет строк' in slack_token_load(str(box))[1]


# ————— транспорт: разбора нет — запрос строит и ошибкой пахнет —————

class _Headers:
    def __init__(self, d):
        self._d = d

    def get(self, key, default=''):
        return self._d.get(key, default)


class _Response:
    """Ответ urllib-подставы: тело как в сети, заголовки как в curl -v."""

    def __init__(self, payload, hdrs):
        self._payload = payload
        self.headers = _Headers(hdrs)

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _Opener:
    """opener.open ничего не шлёт: Request и timeout пишутся в seen, exc — если задан."""

    def __init__(self, seen, payload, hdrs, exc):
        self._seen, self._payload, self._hdrs, self._exc = seen, payload, hdrs, exc

    def open(self, request, timeout=None):
        self._seen.append((request, timeout))
        if self._exc:
            raise self._exc
        return _Response(self._payload, self._hdrs)


def _stub_transport(monkeypatch, payload=b'{"ok": true}', headers=None, exc=None):
    seen = []
    monkeypatch.setattr(urllib.request, 'build_opener',
                        lambda *a, **k: _Opener(seen, payload, dict(headers or {}), exc))
    return seen


def test_api_call_rejects_url_or_empty_method(monkeypatch):
    seen = _stub_transport(monkeypatch)
    for bad in ('', 'https://api.slack.com/api/auth.test'):
        parsed, err = slack_api_call(bad)
        assert parsed is None and 'имя метода' in err
    assert seen == [], 'до валидации имени в транспорт ходить нельзя'


def test_api_call_without_token_and_params_is_bare_get(monkeypatch):
    seen = _stub_transport(monkeypatch)
    parsed, err = slack_api_call('auth.test')
    assert (parsed, err) == ({'ok': True}, None)
    request, timeout = seen[0]
    assert request.full_url == 'https://api.slack.com/api/auth.test'
    assert request.get_method() == 'GET' and request.data is None
    assert timeout == 30


def test_api_call_posts_params_and_token_in_body(monkeypatch):
    seen = _stub_transport(monkeypatch)
    slack_api_call('conversations.history', token='xoxc-1', base='https://api.slack.com/api',
                   params={'channel': 'C0123456789', 'limit': 200},
                   d_cookie='DVAL', b_cookie='BVAL', timeout=7)
    request, timeout = seen[0]
    assert request.get_method() == 'POST' and timeout == 7
    assert json.loads(request.data) == {'channel': 'C0123456789', 'limit': '200', 'token': 'xoxc-1'}
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
    assert query == {'channel': ['C0123456789'], 'limit': ['200']}, 'токен в теле, не в query'
    assert request.get_header('Authorization') == 'Bearer xoxc-1'
    # Content-Type обязан быть с `;charset=utf-8` — без него Slack отвечает invalid_json.
    assert request.get_header('Content-type') == 'application/json;charset=utf-8'
    assert request.get_header('Cookie') == 'd=DVAL; b=BVAL'
    assert request.get_header('Origin') == 'https://slack.com'


def test_api_call_token_in_query_when_body_disabled(monkeypatch):
    seen = _stub_transport(monkeypatch)
    slack_api_call('auth.test', token='xoxc-9', token_in_body='')
    request, _ = seen[0]
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query) == {'token': ['xoxc-9']}
    assert request.data == b'{}'
    assert request.get_header('Authorization') is None


def test_api_call_joins_base_and_method_over_slashes(monkeypatch):
    seen = _stub_transport(monkeypatch)
    slack_api_call('/conversations.list/', base='https://slack.example.invalid/api/')
    assert seen[0][0].full_url == 'https://slack.example.invalid/api/conversations.list'


def test_api_call_gunzips_response_body(monkeypatch):
    _stub_transport(monkeypatch, payload=gzip.compress(b'{"ok": true, "messages": []}'),
                    headers={'Content-Encoding': 'gzip'})
    parsed, err = slack_api_call('conversations.history')
    assert (parsed, err) == ({'ok': True, 'messages': []}, None)


def test_api_call_http_error_keeps_code_and_body_hides_token(monkeypatch):
    exc = urllib.error.HTTPError('https://api.slack.com/api/auth.test', 401, 'Unauthorized', {},
                                 io.BytesIO(b'{"ok": false, "error": "invalid_auth"}'))
    _stub_transport(monkeypatch, exc=exc)
    parsed, err = slack_api_call('auth.test', token='xoxc-1234567890abcdef')
    assert parsed is None and 'HTTP 401' in err and 'invalid_auth' in err
    assert 'xoxc-1234567890abcdef' not in err, 'секрет не должен утекать в отпечаток ошибки'


def test_api_call_network_errors_report_without_query(monkeypatch):
    for exc, needle in ((urllib.error.URLError('no route'), 'не достать'),
                        (http.client.RemoteDisconnected('closed'), 'обрыв коннекта')):
        _stub_transport(monkeypatch, exc=exc)
        parsed, err = slack_api_call('auth.test', token='xoxc-1234567890abcdef', token_in_body='')
        assert parsed is None and needle in err
        assert '?' not in err and 'xoxc-1234567890abcdef' not in err, 'query с токеном не печатается'


def test_api_call_ok_false_is_answer_not_error(monkeypatch):
    _stub_transport(monkeypatch, payload=b'{"ok": false, "error": "ratelimited"}')
    parsed, err = slack_api_call('auth.test')
    assert err is None and parsed == {'ok': False, 'error': 'ratelimited'}


# ————— разбор ответа —————

def test_parse_payload_json_html_and_raw():
    assert _slack_parse_payload('[1, 2]', 'm') == [1, 2]
    assert _slack_parse_payload('{bad json', 'm') == {'raw': '{bad json'}
    parsed = _slack_parse_payload('<html><head>cf</head></html>', 'auth.test')
    assert parsed['ok'] is False and 'html вместо JSON на auth.test' in parsed['error']
    assert _slack_parse_payload('plain', 'm') == {'raw': 'plain'}


def test_decode_body_deflate_and_passthrough():
    assert _slack_decode_body(zlib.compress(b'{"ok": true}'), 'deflate') == '{"ok": true}'
    assert _slack_decode_body(b'{"ok": true}', 'identity') == '{"ok": true}'


# ————— профиль браузера: localStorage и куки —————

def _profile_with_ls(tmp_path, host_dir='https+++app.slack.com', with_table=True, value=None):
    """Профиль-подделка: storage/default/<host_dir>/ls/data.sqlite (реальный sqlite)."""
    ls_dir = tmp_path / 'profile' / 'storage' / 'default' / host_dir / 'ls'
    ls_dir.mkdir(parents=True)
    db = ls_dir / 'data.sqlite'
    conn = sqlite3.connect(db)
    if with_table:
        conn.execute('CREATE TABLE data (key TEXT PRIMARY KEY, value BLOB)')
        if value is not None:
            conn.execute('INSERT INTO data VALUES (?, ?)', ('slack-session', sqlite3.Binary(value)))
    else:
        conn.execute('CREATE TABLE other (key TEXT)')
    conn.commit()
    conn.close()
    return str(tmp_path / 'profile'), str(db)


def test_ls_db_path_finds_dir_when_host_named_with_scheme(tmp_path):
    prof, db = _profile_with_ls(tmp_path)
    path, err = _slack_ls_db_path(prof, 'https://app.slack.com')
    assert err is None and path == db


@pytest.mark.xfail(strict=True, reason="BUG: _slack_ls_db_path делает только "
               "host.replace('://','+++') — дефолтному 'app.slack.com' подставлять нечего, "
               "каталог 'https+++app.slack.com' не собирается и поиск localStorage всегда "
               "мимо (ср. SLACK_LS_DB_PATH)")
def test_ls_db_path_default_host_finds_real_firefox_dir(tmp_path):
    """host по умолчанию `app.slack.com` обязан собирать каталог `https+++app.slack.com` —
    так написано в SLACK_LS_DB_PATH и в docstring (`storage/default/https+++<host>`)."""
    prof, db = _profile_with_ls(tmp_path)
    path, err = _slack_ls_db_path(prof, 'app.slack.com')
    assert path == db, err


def test_ls_db_path_reports_missing_storage(tmp_path):
    path, err = _slack_ls_db_path(str(tmp_path), 'app.slack.com')
    assert path is None and 'нет хранилища localStorage' in err


def _readonly_in_tmp(monkeypatch, tmp_path):
    """Read-only копии sqllite3_ — в tmp_path: дефолт /tmp/.dsh-sqlite наружу писать не должен."""
    monkeypatch.setattr(slack, 'sqllite3_connect_readonly',
                        lambda db, tmp_dir=None: sqllite3_mod.sqllite3_connect_readonly(
                            db, str(tmp_path / 'ro')))


def test_scan_blob_reports_missing_data_table(tmp_path, monkeypatch):
    _readonly_in_tmp(monkeypatch, tmp_path)
    _prof, db = _profile_with_ls(tmp_path, with_table=False)
    rows, err = _slack_scan_blob(db)
    assert rows == [] and "нет таблицы 'data'" in err


@pytest.mark.xfail(strict=True, reason='BUG: SLACK_SECRET_VALUE_RE — str-регексп, а finditer '
               'зовётся по bytes; TypeError «cannot use a string pattern on a bytes-like '
               'object» ловится except и врёт «read-only копия localStorage не читается» — '
               'BLOB-токены не найдутся никогда')
def test_scan_blob_extracts_tokens_from_json_envelopes(tmp_path, monkeypatch):
    """BLOB {key,value} с `xoxc-…` внутри — пара ('xoxc', полный токен); дубли — один раз."""
    _readonly_in_tmp(monkeypatch, tmp_path)
    envelope = json.dumps({'key': 'slack-session', 'value': XOX, 'ms': 0}).encode()
    _prof, db = _profile_with_ls(tmp_path, value=envelope)
    rows, err = _slack_scan_blob(db)
    assert err is None
    assert dict(rows) == {'xoxc': XOX}


def _fake_conn(monkeypatch, db_returned, row=None, fail=None):
    """sqllite3_connect_readonly -> (conn, None) с курсором-подставкой; вернёт журнал SQL."""
    calls = []
    conn = _FakeConn(_Cursor(calls, row, fail))
    monkeypatch.setattr(slack, 'sqllite3_connect_readonly', lambda db, tmp=None: (conn, None))
    monkeypatch.setattr(slack, 'browser_profile_cookies_db', lambda prof: db_returned)
    return calls, conn


class _Cursor:
    def __init__(self, calls, row, fail):
        self._calls, self._row, self._fail = calls, row, fail

    def execute(self, sql, params=()):
        self._calls.append((sql, params))
        if self._fail:
            raise self._fail

    def fetchone(self):
        return self._row


class _FakeConn:
    closed = False

    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def test_extract_cookie_firefox_moz_cookies_bytes_decoded(tmp_path, monkeypatch):
    prof = tmp_path / 'profile'
    prof.mkdir()
    calls, conn = _fake_conn(monkeypatch, '/x/cookies.sqlite', row=(b'DVAL\xe9',))
    value, err = slack_extract_cookie(str(prof), 'd', host='app.slack.com')
    assert (value, err) == ('DVALé', None)
    assert calls == [('SELECT value FROM "moz_cookies" WHERE "host"=? AND name=?',
                      ('app.slack.com', 'd'))]
    assert conn.closed, 'соединение обязано закрываться'


def test_extract_cookie_chromium_uses_host_key(tmp_path, monkeypatch):
    prof = tmp_path / 'profile'
    prof.mkdir()
    calls, _conn = _fake_conn(monkeypatch, str(tmp_path / 'Network' / 'Cookies'), row=('XVAL',))
    value, err = slack_extract_cookie(str(prof), 'x')
    assert (value, err) == ('XVAL', None)
    assert calls[0][0] == 'SELECT value FROM "cookies" WHERE "host_key"=? AND name=?'


def test_extract_cookie_absent_is_empty_string_not_error(tmp_path, monkeypatch):
    prof = tmp_path / 'profile'
    prof.mkdir()
    _calls, conn = _fake_conn(monkeypatch, '/x/cookies.sqlite', row=None)
    assert slack_extract_cookie(str(prof), 'ss') == ('', None)
    assert conn.closed


def test_extract_cookie_errors_are_named(tmp_path, monkeypatch):
    assert slack_extract_cookie(str(tmp_path / 'nope'), 'd')[1].startswith('нет профиля')
    prof = tmp_path / 'profile'
    prof.mkdir()
    monkeypatch.setattr(slack, 'browser_profile_cookies_db', lambda p: '')
    assert 'нет кук' in slack_extract_cookie(str(prof), 'd')[1]
    _calls, conn = _fake_conn(monkeypatch, '/x/cookies.sqlite', fail=sqlite3.Error('locked'))
    parsed, err = slack_extract_cookie(str(prof), 'd')
    assert parsed is None and 'не читается' in err and 'locked' in err
    assert conn.closed


# ————— slack_extract_tokens: поток целиком, хранилища подставные —————

def _no_network_storage(monkeypatch, scan_rows):
    monkeypatch.setattr(slack, '_slack_scan_blob', lambda tmp: scan_rows)


def test_extract_tokens_needs_existing_profile(tmp_path, monkeypatch):
    _no_network_storage(monkeypatch, ([], None))
    assert slack_extract_tokens(str(tmp_path / 'nope'), tmp_dir=str(tmp_path / 'ro')) == \
        ({}, f"нет профиля: {tmp_path / 'nope'}")


def test_extract_tokens_no_storage_in_profile(tmp_path, monkeypatch):
    _no_network_storage(monkeypatch, ([], None))
    (tmp_path / 'profile').mkdir()
    tokens, err = slack_extract_tokens(str(tmp_path / 'profile'), cookie_names=(),
                                       tmp_dir=str(tmp_path / 'ro'))
    assert tokens == {} and 'нет хранилища localStorage' in err


def test_extract_tokens_merges_blob_and_cookie_values(tmp_path, monkeypatch):
    _profile_with_ls(tmp_path)
    _no_network_storage(monkeypatch, ([('xoxc', XOX)], None))
    monkeypatch.setattr(slack, 'slack_extract_cookie',
                        lambda prof, name, host, tmp: ({'d': 'DVAL'}.get(name, ''), None))
    tokens, err = slack_extract_tokens(str(tmp_path / 'profile'), host='https://app.slack.com',
                                       cookie_names=('d', 'b'), tmp_dir=str(tmp_path / 'ro'))
    assert err is None and tokens == {'xoxc': XOX, 'd': 'DVAL'}


def test_extract_tokens_cookie_overrides_blob_value(tmp_path, monkeypatch):
    _profile_with_ls(tmp_path)
    _no_network_storage(monkeypatch, ([('d', 'from-blob')], None))
    monkeypatch.setattr(slack, 'slack_extract_cookie', lambda *a: ('from-cookie', None))
    tokens, err = slack_extract_tokens(str(tmp_path / 'profile'), host='https://app.slack.com',
                                       cookie_names=('d',), tmp_dir=str(tmp_path / 'ro'))
    assert err is None and tokens == {'d': 'from-cookie'}


def test_extract_tokens_lists_all_misses(tmp_path, monkeypatch):
    _profile_with_ls(tmp_path)
    _no_network_storage(monkeypatch, ([], None))
    monkeypatch.setattr(slack, 'slack_extract_cookie', lambda *a: ('', None))
    tokens, err = slack_extract_tokens(str(tmp_path / 'profile'), host='https://app.slack.com',
                                       cookie_names=('d', 'b'), tmp_dir=str(tmp_path / 'ro'))
    assert tokens == {}
    assert "кука 'd' не найдена" in err and "кука 'b' не найдена" in err


def test_extract_tokens_blob_error_propagates(tmp_path, monkeypatch):
    _profile_with_ls(tmp_path)
    _no_network_storage(monkeypatch, (None, 'копия не снялась'))
    assert slack_extract_tokens(str(tmp_path / 'profile'), host='https://app.slack.com',
                                cookie_names=(), tmp_dir=str(tmp_path / 'ro')) == \
        ({}, 'копия не снялась')
