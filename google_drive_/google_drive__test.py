"""Тесты двери к Google Диску: путь к ключу, кэш токена, разбор JWT, запрос, страницы — офлайн.

Ни одного обращения к googleapis.com: HTTP подменён на каждом входе, ключ — temporary RSA
из `tmp_path`. Проверяется настоящая логика: как собирается адрес и параметры, чем
отличается `absent_ok`, как ведёт себя кэш токена и потолки страниц.
"""
import asyncio
import base64
import json
import time
from contextlib import asynccontextmanager

import pytest

import google_drive_.google_drive_ as gd
from google_drive_.google_drive_ import (GOOGLE_DRIVE_API, GOOGLE_DRIVE_FIELDS,
                                         GOOGLE_DRIVE_FIELDS_BY_ID, GOOGLE_DRIVE_SCOPE,
                                         GOOGLE_DRIVE_TOKEN_URL)

# ————— подставные —————


class _Resp:
    """Ответ httpx-клиента: статус, JSON, текст, байты — что попросили."""

    def __init__(self, status=200, json_data=None, text='', content=b'', headers=None):
        self.status_code = status
        self._json = json_data
        self.text = text
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._json if self._json is not None else json.loads(self.text)


def _http(monkeypatch, module, get=None, post=None, calls=None):
    """Подменяет `http_pool_client` модуля: запросы пишутся в `calls`, ответы — из `get`/`post`."""
    calls = calls if calls is not None else []

    class _Client:
        async def get(self, url, params=None, headers=None, **kw):
            calls.append({'kind': 'get', 'url': url, 'params': params,
                          'headers': headers, 'kw': kw})
            return get(url) if callable(get) else get

        async def post(self, url, data=None, **kw):
            calls.append({'kind': 'post', 'url': url, 'data': data, 'kw': kw})
            return post(url, data) if callable(post) else post

    @asynccontextmanager
    async def fake_client(**kw):
        calls.append({'kind': 'client', 'kw': kw})
        yield _Client()

    monkeypatch.setattr(module, 'http_pool_client', fake_client)
    return calls


def _rsa_key_json(tmp_path, name='sa.json'):
    """JSON-ключ сервисного аккаунта с живым RSA-ключом — подписать есть чем, сети нет."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pem = private.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    path = tmp_path / name
    path.write_text(json.dumps({'type': 'service_account',
                                'client_email': 'bot@proj.iam.gserviceaccount.com',
                                'private_key': pem}), encoding='utf-8')
    return path, private


def _untouched_token(monkeypatch):
    """Токен без крипто- и сетевой части: чтобы тесты `google_drive_get` не подписывали JWT."""
    async def fake_token(key_path='', scope=''):
        return 'TOK'
    monkeypatch.setattr(gd, 'google_drive_token', fake_token)


# ————— путь к ключу —————


def test_key_path_absolute_passes_through(monkeypatch, tmp_path):
    """Абсолютный путь вызывающего не переделывается — корень проекта к нему не приклеивается."""
    monkeypatch.setattr(gd, 'config_get', lambda k, d='': tmp_path / 'from-config.json')
    got = gd._key_path(str(tmp_path / 'given.json'))
    assert got == str(tmp_path / 'given.json')


def test_key_path_relative_resolved_from_project_root(monkeypatch, tmp_path):
    """Относительный путь из настроек считается от корня проекта, а не от cwd."""
    monkeypatch.setattr(gd, 'config_get', lambda k, d='': 'google_drive/sa.json')
    import project_.project_ as proj
    monkeypatch.setattr(proj, 'project_root', lambda: tmp_path)
    assert gd._key_path('') == str(tmp_path / 'google_drive/sa.json')


def test_key_path_absolute_value_from_config_not_rebased(monkeypatch, tmp_path):
    """Абсолютный путь в настройке остаётся абсолютным — корень проекта не приклеивается дважды."""
    monkeypatch.setattr(gd, 'config_get', lambda k, d='': str(tmp_path / 'keys' / 'sa.json'))
    assert gd._key_path('') == str(tmp_path / 'keys' / 'sa.json')


def test_key_path_missing_raises(monkeypatch):
    """Ни ключа в вызове, ни настройки — внятный `RuntimeError`, а не `FileNotFoundError` ниже."""
    monkeypatch.setattr(gd, 'config_get', lambda k, d='': '')
    try:
        gd._key_path('')
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'GOOGLE_DRIVE_KEY' in str(err)


# ————— кэш токена —————


def test_token_cached_between_calls(monkeypatch):
    """Второй вызов берёт токен из кэша, а не подписывает заново JWT."""
    monkeypatch.setattr(gd, '_tokens', {})
    calls = []

    async def fake_fetch(key_path, scope):
        calls.append(key_path)
        return 'TOK-1', 3600

    monkeypatch.setattr(gd, '_token_fetch', fake_fetch)
    key = '/keys/sa.json'
    monkeypatch.setattr(gd, '_key_path', lambda p='': key)

    async def use():
        return await gd.google_drive_token(), await gd.google_drive_token()

    assert asyncio.run(use()) == ('TOK-1', 'TOK-1')
    assert len(calls) == 1


def test_token_expired_is_refetched(monkeypatch):
    """Просроченный кэш не спасает: свежий токен подписывается заново."""
    monkeypatch.setattr(gd, '_tokens', {'/k.json': ('OLD', time.time() - 1)})
    monkeypatch.setattr(gd, '_key_path', lambda p='': '/k.json')

    async def fake_fetch(key_path, scope):
        return 'NEW', 3600

    monkeypatch.setattr(gd, '_token_fetch', fake_fetch)
    assert asyncio.run(gd.google_drive_token()) == 'NEW'


def test_token_short_expiry_keeps_small_reserve(monkeypatch):
    """Короткоживущий токен кэшируется с потолком в 30 с, а не отрицательным запасом."""
    monkeypatch.setattr(gd, '_tokens', {})
    monkeypatch.setattr(gd, '_key_path', lambda p='': '/k.json')

    async def fake_fetch(key_path, scope):
        return 'TOK', 60      # меньше GOOGLE_DRIVE_TOKEN_SPARE — сработает пол 30 с

    monkeypatch.setattr(gd, '_token_fetch', fake_fetch)
    asyncio.run(gd.google_drive_token())
    _, until = gd._tokens['/k.json']
    assert 25 < until - time.time() <= 30


def test_token_default_scope_reaches_fetch(monkeypatch):
    """Пустой `scope` — это `drive.readonly`, а не пустая область."""
    monkeypatch.setattr(gd, '_tokens', {})
    monkeypatch.setattr(gd, '_key_path', lambda p='': '/k.json')
    seen = {}

    async def fake_fetch(key_path, scope):
        seen['scope'] = scope
        return 'TOK', 3600

    monkeypatch.setattr(gd, '_token_fetch', fake_fetch)
    asyncio.run(gd.google_drive_token())
    assert seen['scope'] == GOOGLE_DRIVE_SCOPE


@pytest.mark.xfail(strict=True, reason='BUG: кэш токена ключуется только путём к ключу '
                                       'и игнорирует scope: второй вызов с другой областью '
                                       'получает чужой токен из кэша')
def test_token_cache_is_scope_aware(monkeypatch):
    """Разные scope на одном ключе обязаны давать разные токены."""
    monkeypatch.setattr(gd, '_tokens', {})
    monkeypatch.setattr(gd, '_key_path', lambda p='': '/k.json')

    async def fake_fetch(key_path, scope):
        return f'TOK[{scope}]', 3600

    monkeypatch.setattr(gd, '_token_fetch', fake_fetch)

    async def use():
        await gd.google_drive_token(scope='scope-a')
        return await gd.google_drive_token(scope='scope-b')

    assert asyncio.run(use()) == 'TOK[scope-b]'


# ————— подпись и обмен токена —————


def test_token_fetch_signs_jwt_and_exchanges_it(monkeypatch, tmp_path):
    """JWT: заголовок RS256, верная подпись, claims по адресу — и обмен на access-токен."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    key_path, private = _rsa_key_json(tmp_path)
    calls = _http(monkeypatch, gd, post=_Resp(200, {'access_token': 'AT', 'expires_in': 3600}))

    got = asyncio.run(gd._token_fetch(str(key_path), 'the-scope'))
    assert got == ('AT', 3600)

    post = [c for c in calls if c['kind'] == 'post'][0]
    assert post['url'] == GOOGLE_DRIVE_TOKEN_URL
    assert post['data']['grant_type'] == 'urn:ietf:params:oauth:grant-type:jwt-bearer'
    head, body, sig = post['data']['assertion'].split('.')
    pad = lambda raw: raw + b'=' * (-len(raw) % 4)
    claims = json.loads(base64.urlsafe_b64decode(pad(body.encode())))
    assert json.loads(base64.urlsafe_b64decode(pad(head.encode())))['alg'] == 'RS256'
    assert claims['iss'] == 'bot@proj.iam.gserviceaccount.com'
    assert claims['aud'] == GOOGLE_DRIVE_TOKEN_URL
    assert claims['scope'] == 'the-scope'
    assert claims['exp'] - claims['iat'] == 3600
    private.public_key().verify(                        # подпись настоящая, не заглушка
        base64.urlsafe_b64decode(pad(sig.encode())),
        f'{head}.{body}'.encode(), padding.PKCS1v15(), hashes.SHA256())


def test_token_fetch_unreadable_key_raises(tmp_path):
    """Нет файла ключа — «не читается», а не трейсбек из `Path.read_text`."""
    try:
        asyncio.run(gd._token_fetch(str(tmp_path / 'nope.json'), 'scope'))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'не читается' in str(err)


def test_token_fetch_wrong_key_type_raises(tmp_path):
    """`authorized_user` вместо сервисного аккаунта — отказ по месту, без попытки подписать."""
    path = tmp_path / 'other.json'
    path.write_text(json.dumps({'type': 'authorized_user'}), encoding='utf-8')
    try:
        asyncio.run(gd._token_fetch(str(path), 'scope'))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'не ключ сервисного аккаунта' in str(err)


def test_token_fetch_google_refusal_raises(monkeypatch, tmp_path):
    """Google отказал в токене — статус и хвост ответа в тексте, без `KeyError['access_token']`."""
    key_path, _ = _rsa_key_json(tmp_path)      # ключ настоящий: до отказа должен дойти до POST
    calls = _http(monkeypatch, gd, post=_Resp(401, text='unauthorized_client'))
    try:
        asyncio.run(gd._token_fetch(str(key_path), 'scope'))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'Google не выдал токен (401)' in str(err)
    assert [c for c in calls if c['kind'] == 'post'][0]['url'] == GOOGLE_DRIVE_TOKEN_URL


# ————— запрос к API —————


def test_get_builds_url_params_and_auth(monkeypatch):
    """Ведущий слэш пути снимается, токен — в `Authorization`, параметры — как есть."""
    _untouched_token(monkeypatch)
    calls = _http(monkeypatch, gd, get=_Resp(200, {'ok': 1}))

    got = asyncio.run(gd.google_drive_get('/files', {'q': 'x'}))
    assert got == {'ok': 1}
    req = [c for c in calls if c['kind'] == 'get'][0]
    assert req['url'] == f'{GOOGLE_DRIVE_API}/files'
    assert req['params'] == {'q': 'x'}
    assert req['headers']['Authorization'] == 'Bearer TOK'


def test_get_404_raises_without_absent_ok(monkeypatch):
    """`404` без `absent_ok` — отказ, а не пустой словарь."""
    _untouched_token(monkeypatch)
    _http(monkeypatch, gd, get=_Resp(404, text='not found'))
    try:
        asyncio.run(gd.google_drive_get('files/abc'))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert '404' in str(err)


def test_get_absent_ok_404_returns_empty_dict(monkeypatch):
    """`absent_ok` — «такого не видно» это ответ: пустой словарь, не исключение."""
    _untouched_token(monkeypatch)
    _http(monkeypatch, gd, get=_Resp(404, text='not found'))
    assert asyncio.run(gd.google_drive_get('files/abc', absent_ok=True)) == {}


def test_get_disabled_api_named_apart(monkeypatch):
    """Выключенный Drive API узнаётся по тексту отказа и называется прямо."""
    _untouched_token(monkeypatch)
    _http(monkeypatch, gd, get=_Resp(403, text="Drive API has not been used in project 123"))
    try:
        asyncio.run(gd.google_drive_get('files'))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'не включён' in str(err)


def test_error_words_truncates_body():
    """Тело отказа длиннее 300 символов — в текст попадает обрубленная копия."""
    text = gd._error_words(500, 'x' * 1000)
    assert 'x' * 300 in text and 'x' * 301 not in text
    assert '(500)' in text


def test_error_words_access_not_configured_marker():
    """Второй вариант разметки `accessNotConfigured` — тот же внятный текст."""
    assert 'не включён' in gd._error_words(403, 'reason: accessNotConfigured')


# ————— запись по номеру и список —————


def test_file_by_id_asks_with_byid_fields_and_absent_ok(monkeypatch):
    """`google_drive_file`: путь `files/<id>`, поля с `parents`, `absent_ok=True`."""
    seen = []

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        seen.append((path, params, absent_ok))
        return {'id': 'abc'}

    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    assert asyncio.run(gd.google_drive_file('abc')) == {'id': 'abc'}
    (path, params, absent_ok), = seen
    assert path == 'files/abc' and absent_ok is True
    assert params['fields'] == GOOGLE_DRIVE_FIELDS_BY_ID
    assert params['fields'].endswith('parents')
    assert params['supportsAllDrives'] == 'true'


def test_file_fields_override_keeps_parents_request_out(monkeypatch):
    """Свои `fields` перебивают набор по умолчанию."""
    seen = {}

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        seen.update(params)
        return {}

    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    asyncio.run(gd.google_drive_file('abc', fields='id'))
    assert seen['fields'] == 'id'


def test_list_single_page_builds_full_params(monkeypatch):
    """Одна страница: `q`, `pageSize=1000`, порядок `name_natural`, без `pageToken`."""
    seen = []

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        seen.append(params)
        return {'files': [{'id': 'a'}]}

    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    out = asyncio.run(gd.google_drive_list("'R' in parents"))
    assert out == [{'id': 'a'}]
    params, = seen
    assert params['q'] == "'R' in parents"
    assert params['fields'] == GOOGLE_DRIVE_FIELDS
    assert params['pageSize'] == 1000
    assert params['orderBy'] == 'name_natural'
    assert 'pageToken' not in params


def test_list_follows_page_token_and_concatenates(monkeypatch):
    """`nextPageToken` дочитывается второй страницей и склеивается в один список."""
    pages = [{'files': [{'id': '1'}], 'nextPageToken': 'p2'}, {'files': [{'id': '2'}]}]
    seen = []

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        seen.append(params)
        return pages[len(seen) - 1]

    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    out = asyncio.run(gd.google_drive_list('q'))
    assert [row['id'] for row in out] == ['1', '2']
    assert 'pageToken' not in seen[0] and seen[1]['pageToken'] == 'p2'


def test_list_pages_max_caps_infinite_token(monkeypatch):
    """Диск вечно отдаёт `nextPageToken` — обход останавливается на потолке страниц."""

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        fake_get.calls += 1
        return {'files': [{'id': str(fake_get.calls)}], 'nextPageToken': 'again'}

    fake_get.calls = 0
    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    out = asyncio.run(gd.google_drive_list('q', pages_max=3))
    assert len(out) == 3 and fake_get.calls == 3


def test_list_pages_max_zero_still_asks_once(monkeypatch):
    """Нулевой потолок — предохранитель `max(..., 1)`: один запрос всё равно уходит."""

    async def fake_get(path, params=None, key_path='', absent_ok=False):
        fake_get.calls += 1
        return {'files': []}

    fake_get.calls = 0
    monkeypatch.setattr(gd, 'google_drive_get', fake_get)
    assert asyncio.run(gd.google_drive_list('q', pages_max=0)) == []
    assert fake_get.calls == 1
