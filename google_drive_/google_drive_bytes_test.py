"""Тесты байтов Диска: адрес превью, оригинал, редирект-отказ — офлайн, с подменённым HTTP.

Сети нет: `google_drive_token` и `http_pool_client` подменены. Проверяются решения модуля —
какой адрес взять для превью, что оригинал зовётся через `alt=media`, и что `302` — это
страница входа, а не картинка.
"""
import asyncio
from contextlib import asynccontextmanager

import google_drive_.google_drive_bytes as gb
from google_drive_.google_drive_ import GOOGLE_DRIVE_API
from google_drive_.google_drive_bytes import (GOOGLE_DRIVE_THUMB_BY_ID,
                                              GOOGLE_DRIVE_THUMB_SIZES, _thumb_url)

# ————— подставные —————


class _Resp:
    def __init__(self, status=200, content=b'', content_type='image/png', text=''):
        self.status_code = status
        self.content = content
        self.text = text
        self.headers = {'Content-Type': content_type} if content_type else {}


def _http(monkeypatch, response, calls=None):
    """`http_pool_client` модуля подменён: единственный GET отдаёт `response`, всё пишется в `calls`."""
    calls = calls if calls is not None else []

    class _Client:
        async def get(self, url, params=None, headers=None, **kw):
            calls.append({'url': url, 'params': params, 'headers': headers, 'kw': kw})
            return response

    @asynccontextmanager
    async def fake_client(**kw):
        calls.append({'client_kw': kw})
        yield _Client()

    monkeypatch.setattr(gb, 'http_pool_client', fake_client)
    monkeypatch.setattr(gb, 'google_drive_token',
                        lambda *a, **kw: _token_coro())
    return calls


async def _token_coro():
    return 'TOK'


def _run(file, width=0):
    return asyncio.run(gb.google_drive_bytes(file, width))


# ————— адрес превью —————


def test_thumb_url_replaces_suffix_not_appends():
    """У записи с `=s220` спрашивают 400 — суффикс заменяется, а не дописывается вторым."""
    url = _thumb_url({'thumbnailLink': 'https://lh3.googleusercontent.com/x/KEY=s220'}, 400)
    assert url == 'https://lh3.googleusercontent.com/x/KEY=s400'
    assert '=s220=s400' not in url


def test_thumb_url_link_without_suffix_gets_one():
    """Ссылка без суффикса — превью нужного размера дописывается одним `=s`."""
    assert _thumb_url({'thumbnailLink': 'https://lh3.googleusercontent.com/x/KEY'}, 800) == \
        'https://lh3.googleusercontent.com/x/KEY=s800'


def test_thumb_url_from_record_without_link_falls_to_id():
    """Запись без `thumbnailLink` (свежезалитый файл) — адрес по одному номеру."""
    assert _thumb_url({'id': 'AbC-123_x'}, 200) == \
        GOOGLE_DRIVE_THUMB_BY_ID.format(file_id='AbC-123_x', size=200)


def test_thumb_url_from_plain_id():
    """Строка-id вместо записи — тот же адрес по номеру, лишних полей не нужно."""
    assert _thumb_url('AbC-123_x', 1600) == \
        f'https://lh3.googleusercontent.com/d/AbC-123_x=s1600'


# ————— ширины —————


def test_width_not_from_set_rejected_before_any_request(monkeypatch):
    """Ширина вне набора — отказ до токена и до сети: зря трафик не гоняют."""
    asked = []
    monkeypatch.setattr(gb, 'google_drive_token',
                        lambda *a, **kw: asked.append(1) or _token_coro())
    calls = _http(monkeypatch, _Resp())
    del calls[:]                       # счёт на запросы, клиент не должен дёргаться
    try:
        _run({'id': 'x'}, width=300)
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'не из набора' in str(err) and '300' in str(err)
    assert not asked and not [c for c in calls if 'url' in c]


def test_allowed_sizes_all_accepted(monkeypatch):
    """Каждый размер из `GOOGLE_DRIVE_THUMB_SIZES` проходит и попадает в адрес."""
    for size in GOOGLE_DRIVE_THUMB_SIZES:
        calls = _http(monkeypatch, _Resp(200, content=b'px'))
        _run('FILEID', width=size)
        assert [c for c in calls if 'url' in c][-1]['url'].endswith(f'=s{size}')


# ————— запрос и ответ —————


def test_preview_fetches_thumb_url_with_auth(monkeypatch):
    """Превью: адрес с суффиксом, токен в заголовке, редиректы не сворачиваются молча."""
    calls = _http(monkeypatch, _Resp(200, content=b'PNG', content_type='image/png'))
    raw, kind = _run({'id': 'FILEID', 'thumbnailLink': 'https://lh3/x/KEY=s220'}, width=400)
    assert (raw, kind) == (b'PNG', 'image/png')
    req = [c for c in calls if 'url' in c][0]
    assert req['url'] == 'https://lh3/x/KEY=s400'
    assert req['headers']['Authorization'] == 'Bearer TOK'
    assert [c for c in calls if 'client_kw' in c][0]['client_kw']['follow_redirects'] is False


def test_original_goes_through_files_alt_media(monkeypatch):
    """Оригинал — `files/<id>?alt=media`, а не превью: ширина 0 означает всю величину."""
    calls = _http(monkeypatch, _Resp(200, content=b'JPEG' * 10, content_type='image/jpeg'))
    raw, kind = _run({'id': 'FILEID'})
    req = [c for c in calls if 'url' in c][0]
    assert req['url'] == f'{GOOGLE_DRIVE_API}/files/FILEID'
    assert req['params']['alt'] == 'media'
    assert req['params']['supportsAllDrives'] == 'true'
    assert (raw, kind) == (b'JPEG' * 10, 'image/jpeg')


def test_original_from_plain_string_id(monkeypatch):
    """Строка вместо записи Диска — тот же оригинал по номеру."""
    calls = _http(monkeypatch, _Resp(200, content=b'X'))
    _run('FILEID')
    assert [c for c in calls if 'url' in c][0]['url'].endswith('/files/FILEID')


def test_redirect_is_login_refusal_not_content(monkeypatch):
    """`302` — страница входа вместо bytes: назвать отказ, а не сохранить HTML под картинку."""
    _http(monkeypatch, _Resp(302, content=b'<html>login</html>'))
    try:
        _run('FILEID', width=400)
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'увёл на вход' in str(err)


def test_error_status_named_with_code(monkeypatch):
    """Не-200 без редиректа — код и хвост ответа в тексте отказа."""
    _http(monkeypatch, _Resp(403, text='permission denied'))
    try:
        _run('FILEID')
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert '403' in str(err) and 'permission denied' in str(err)


def test_missing_content_type_yields_empty_kind(monkeypatch):
    """Заголовка нет — тип пустой строкой, а не `KeyError`."""
    _http(monkeypatch, _Resp(200, content=b'X', content_type=''))
    assert _run('FILEID', width=200) == (b'X', '')


def test_bytes_wait_runs_coroutine(monkeypatch):
    """Синхронный вход — то же, что асинхронный (для CLI и скриптов)."""
    _http(monkeypatch, _Resp(200, content=b'W', content_type='image/webp'))
    assert gb.google_drive_bytes_wait('FILEID', width=200) == (b'W', 'image/webp')
