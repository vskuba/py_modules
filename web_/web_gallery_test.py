"""Тесты галереи `web_gallery`: отжатие суффиксов и сводка — офлайн, HTTP кукла.

`httpx.AsyncClient` подменён в самом модуле httpx: `web_gallery` импортирует
его внутри функций, адресного имени в модуле нет.
"""
import asyncio
import json

import httpx
import pytest

from web_ import web_gallery


class _Resp:
    def __init__(self, status=200, text='', content=b''):
        self.status_code = status
        self.text = text
        self.content = content

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f'HTTP {self.status_code}')


def _client(routes):
    def factory(**kw):
        class C:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url):
                return routes[url]
        return C()
    return factory


# ————— отжатие суффикса —————

@pytest.mark.parametrize('thumb,base', [
    ('https://x/a-s.jpg', 'a.jpg'),
    ('https://x/a-thumb.png', 'a.png'),
    ('https://x/a-200x200.jpg', 'a.jpg'),
    ('https://x/a_small.webp', 'a.webp'),
    ('https://x/a@2x.jpg', 'a.jpg'),
])
def test_original_strips_thumb_suffix_and_flags_guess(thumb, base):
    """Оригинал = имя без суффикса; если отжат — оригинал угадан (fallback не пуст)."""
    orig, guess = web_gallery._original(thumb)
    assert orig.endswith('/' + base)
    assert guess == (thumb if base != thumb.rsplit('/', 1)[-1] else '')


def test_original_without_suffix_is_not_a_guess():
    """Нет суффикса — ссылка и есть настоящий оригинал, угадывать нечего."""
    assert web_gallery._original('https://x/a.jpg') == ('https://x/a.jpg', '')


@pytest.mark.xfail(strict=True,
                   reason='BUG: _original берёт rsplit(".",1)[1] без проверки: '
                          'url с точкой в каталоге и без расширения в имени '
                          '(src="v1.2/photo" проходит фильтр \'.\' in x) '
                          'уроняет web_gallery с IndexError')
def test_original_url_without_file_extension_survives():
    """Файл без расширения — не повод ронять разбор всей страницы."""
    orig, guess = web_gallery._original('https://x/v1.2/photo')
    assert orig == 'https://x/v1.2/photo'


# ————— выборка из HTML —————

def _gallery(monkeypatch, html, url='https://site.example/g/page'):
    monkeypatch.setattr(httpx, 'AsyncClient', _client({url: _Resp(200, html)}))
    return asyncio.run(web_gallery.web_gallery(url))


def test_gallery_prefers_dumped_original_over_guess(monkeypatch):
    """Миниатюра + оригинал в одном теге: в список попадает a.jpg, угадки нет."""
    rows = _gallery(monkeypatch,
                    '<img src="/img/a-s.jpg" data-src="/img/a.jpg">')
    assert rows == [{'url': 'https://site.example/img/a.jpg', 'fallback': ''}]


def test_gallery_only_guess_keeps_fallback(monkeypatch):
    """В дампе только миниатюра — оригинал угадан, fallback обязан остаться."""
    rows = _gallery(monkeypatch, '<img src="/img/b-thumb.jpg">')
    assert rows == [{'url': 'https://site.example/img/b.jpg',
                     'fallback': 'https://site.example/img/b-thumb.jpg'}]


def test_gallery_srcset_variants_merge_and_query_dropped(monkeypatch):
    """srcset с дескрипторами и `?v=`: варианты одного фото — одна строка, guess первой."""
    rows = _gallery(monkeypatch,
                    '<img srcset="/img/c-200x200.jpg 200w, /img/c-s.jpg 1w" '
                    'src="/img/c.png?v=3">')
    urls = sorted(r['url'] for r in rows)
    assert urls == ['https://site.example/img/c.jpg',
                    'https://site.example/img/c.png']
    c = [r for r in rows if r['url'].endswith('c.jpg')][0]
    assert c['fallback'] == 'https://site.example/img/c-200x200.jpg'


def test_gallery_skips_service_graphics(monkeypatch):
    """svg/ico — служебная графика, в фото не идёт; тег без картинок — пусто."""
    rows = _gallery(monkeypatch,
                    '<img src="/logo.svg"><img src="/fav.ico"><p>text</p>')
    assert rows == []


# ————— закачка —————

def test_download_falls_back_on_404_and_writes_manifest(monkeypatch, tmp_path):
    """Угаанный оригинал 404 — качаем fallback, имя файла — оригинал, реестр дописан."""
    items = [{'url': 'https://site.example/img/x.jpg',
              'fallback': 'https://site.example/img/x-s.jpg'}]
    routes = {'https://site.example/img/x.jpg': _Resp(404),
              'https://site.example/img/x-s.jpg': _Resp(200, content=b'JPEGDATA')}
    monkeypatch.setattr(httpx, 'AsyncClient', _client(routes))

    rows = asyncio.run(web_gallery.web_gallery_download(items, str(tmp_path)))

    assert rows == [{'file': 'x.jpg', 'url': 'https://site.example/img/x-s.jpg'}]
    assert (tmp_path / 'x.jpg').read_bytes() == b'JPEGDATA'
    manifest = json.loads((tmp_path / 'gallery.json').read_text())
    assert manifest[0]['file'] == 'x.jpg'


def test_download_skips_already_fetched_files(monkeypatch, tmp_path):
    """Файл по имени уже скачан — повторного запроса нет, реестр не раздут."""
    (tmp_path / 'y.jpg').write_bytes(b'old')
    (tmp_path / 'gallery.json').write_text(
        json.dumps([{'file': 'y.jpg', 'url': 'u'}]))
    calls = []

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            calls.append(url)
            return _Resp(200, content=b'new')
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    rows = asyncio.run(web_gallery.web_gallery_download(
        [{'url': 'https://site.example/y.jpg', 'fallback': ''}], str(tmp_path)))
    assert rows == [] and calls == []
    assert (tmp_path / 'y.jpg').read_bytes() == b'old'


def test_download_reports_error_when_both_variants_dead(monkeypatch, tmp_path):
    """Ни оригинал, ни fallback — строка {'err': имя}, файл не создан."""
    routes = {u: _Resp(404) for u in
              ('https://site.example/z.jpg', 'https://site.example/z-s.jpg')}
    monkeypatch.setattr(httpx, 'AsyncClient', _client(routes))
    rows = asyncio.run(web_gallery.web_gallery_download(
        [{'url': 'https://site.example/z.jpg',
          'fallback': 'https://site.example/z-s.jpg'}], str(tmp_path)))
    assert rows == [{'err': 'z.jpg'}]
    assert not (tmp_path / 'z.jpg').exists()
