"""Тесты Instagram-дампа `web_insta`: разбор поларис-JSON и закачка — офлайн.

Браузера нет по замыслу модуля; httpx — кукла. Проверяется парсер реального
дампа: кандидатов из `image_versions2`, ближайший `pk`, `\u0026` в подписи,
дедуп карусели по pk и имена-хэши при скачивании.
"""
import asyncio
import hashlib
import json

import httpx
import pytest

from web_ import web_insta


def _post(pk, taken_at, cands, tail=''):
    """Кусок дампа: объект поста с pk/taken_at и блоком кандидатов как есть."""
    return (f'{{"pk":"{pk}","taken_at":{taken_at},"edge_media_to_parent":{{}},'
            f'"image_versions2":{{"candidates":{cands}}},"more":{tail}')


def _cands(url, small_w=320, big_w=1080):
    """Два кандидата: миниатюра и оригинал, url в инстаграмном экранировании."""
    esc = url.replace('&', '\\u0026').replace('/', '\\/')
    return (f'[{{"url":"{esc}","width":{small_w},"height":{small_w}}},'
            f'{{"url":"{esc}","width":{big_w},"height":1350}}]')


# ————— разбор дампа —————

def test_parse_takes_biggest_candidate_and_unescapes_signed_url():
    """Берём максимальный по пикселям кандидат; `\u0026` подписи — настоящий `&`."""
    html = _post('123456789', 1700000000,
                 _cands('https://cdn.example.com/a.jpg?sig=A&e=1'))
    [row] = web_insta._parse(html)
    assert row == {'pk': '123456789', 'taken_at': 1700000000,
                   'url': 'https://cdn.example.com/a.jpg?sig=A&e=1',
                   'w': 1080, 'h': 1350}


def test_parse_carousel_dedupes_by_nearest_pk():
    """Карусель: у элементов один pk сверху — в список попадёт одна строка."""
    html = _post('987654321', 1700000001,
                 _cands('https://cdn.example.com/1.jpg', big_w=640),
                 tail=_post('987654321', 1700000001,
                            _cands('https://cdn.example.com/2.jpg', big_w=640)))
    rows = web_insta._parse(html)
    assert len(rows) == 1 and rows[0]['url'].endswith('1.jpg')


def test_parse_two_posts_kept_in_dump_order():
    """Два поста — две строки, порядок — как в дампе; pk/taken_at каждого свои."""
    html = _post('111111', 100, _cands('https://cdn/x1.jpg', big_w=400),
                 tail=_post('222222', 200, _cands('https://cdn/x2.jpg', big_w=400)) + '}')
    rows = web_insta._parse(html)
    assert [r['pk'] for r in rows] == ['111111', '222222']
    assert [r['taken_at'] for r in rows] == [100, 200]


def test_parse_without_pk_dedupes_by_url():
    """pk рядом нет — ключом служит сам url: повтор не дублируется, pk пустой."""
    html = _post('', 0, _cands('https://cdn/y.jpg', big_w=500),
                 tail=_post('', 0, _cands('https://cdn/y.jpg', big_w=500)))
    rows = web_insta._parse(html.replace('"pk":"",', ''))
    assert len(rows) == 1 and rows[0]['pk'] == '' and rows[0]['taken_at'] == 0


def test_parse_skips_unparsable_block_and_keeps_the_rest():
    """Битый JSON кандидатов — блок мимо, следующий в той же странице читается."""
    html = ('zz"image_versions2":{"candidates":[{"url":}],' +
            _post('555555', 42, _cands('https://cdn/z.jpg', big_w=400)))
    rows = web_insta._parse(html)
    assert len(rows) == 1 and rows[0]['pk'] == '555555'


def test_balanced_walks_nested_and_names_the_rot():
    """Индекс за массивом с вложенными скобками; незакрытый массив — ValueError."""
    assert web_insta._balanced('[[1],[2]]tail', 0) == 9
    with pytest.raises(ValueError, match='несбалансированный'):
        web_insta._balanced('"image_versions2":{"candidates":[[', 0)


# ————— запрос и закачка —————

class _Resp:
    def __init__(self, text='', status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f'HTTP {self.status_code}')


def _client(routes, seen):
    class C:
        def __init__(self, **kw):
            seen['kw'] = kw

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            seen['url'] = url
            return routes[url]

        def stream(self, method, url):
            seen.setdefault('streamed', []).append(url)
            body = routes[url]
            class R:
                status_code = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                async def aiter_bytes(self):
                    for i in range(0, len(body), 8):
                        yield body[i:i + 8]
            return R()
    return C


def test_posts_normalizes_bare_login_and_uses_crawler_ua(monkeypatch):
    """«nights» разворачивается в профиль; под crawler-UA иначе get 624-килобайтную стену."""
    seen = {}
    dump = _post('313131', 77, _cands('https://cdn/n.jpg', big_w=400))
    monkeypatch.setattr(httpx, 'AsyncClient',
                        _client({'https://www.instagram.com/nights/': _Resp(dump)}, seen))
    rows = asyncio.run(web_insta.web_insta_posts('nights'))
    assert seen['url'] == 'https://www.instagram.com/nights/'
    assert seen['kw']['headers']['User-Agent'] == web_insta.WEB_INSTA_UA
    assert rows[0]['pk'] == '313131'


def test_download_names_by_content_hash_and_writes_registry(monkeypatch, tmp_path):
    """Имена — sha256 содержимого, posts.json дополняется, а не перезаписывается."""
    (tmp_path / 'posts.json').write_text(
        json.dumps([{'file': 'dead' * 16 + '.jpg', 'pk': '0', 'taken_at': 0}]))
    a, b = b'AAAA' * 10, b'BBBB' * 10
    seen = {}
    monkeypatch.setattr(httpx, 'AsyncClient',
                        _client({'http://cdn/a': a, 'http://cdn/b': b}, seen))
    posts = [{'pk': '1', 'taken_at': 1, 'url': 'http://cdn/a'},
             {'pk': '2', 'taken_at': 2, 'url': 'http://cdn/b'}]

    rows = asyncio.run(web_insta.web_insta_download(posts, str(tmp_path)))

    ha = hashlib.sha256(a).hexdigest()[:32]
    assert [r['file'] for r in rows] == [ha + '.jpg',
                                         hashlib.sha256(b).hexdigest()[:32] + '.jpg']
    assert (tmp_path / (ha + '.jpg')).read_bytes() == a
    reg = json.loads((tmp_path / 'posts.json').read_text())
    assert len(reg) == 3 and reg[0]['pk'] == '0'          # старая запись цела


@pytest.mark.xfail(strict=True,
                   reason='BUG: _seen_rows собирает в seen имена файлов с ".jpg", '
                          'проверка в one() сравнивает хеш без расширения — '
                          'пересечения нет, скачанное при каждом прогоне '
                          'перезаливается заново (обещание дока "не перекачивается" мертво)')
def test_download_skips_content_already_in_registry(monkeypatch, tmp_path):
    """Контент с этим хэшем уже в реестре — файл не пишется повторно, строк нет."""
    a = b'CCCC' * 10
    h = hashlib.sha256(a).hexdigest()[:32]
    (tmp_path / 'posts.json').write_text(
        json.dumps([{'file': h + '.jpg', 'pk': '1', 'taken_at': 1}]))
    seen = {}
    monkeypatch.setattr(httpx, 'AsyncClient', _client({'http://cdn/a': a}, seen))
    rows = asyncio.run(web_insta.web_insta_download(
        [{'pk': '1', 'taken_at': 1, 'url': 'http://cdn/a'}], str(tmp_path)))
    assert rows == [] and not (tmp_path / (h + '.jpg')).exists()


def test_download_reports_http_error_per_post(monkeypatch, tmp_path):
    """Ссылка протухла (не 200) — это err в строке поста, остальные не при чём."""
    class C:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url):
            class R:
                status_code = 403

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                async def aiter_bytes(self):
                    if False:
                        yield b''
            return R()
    monkeypatch.setattr(httpx, 'AsyncClient', C)
    rows = asyncio.run(web_insta.web_insta_download(
        [{'pk': '9', 'taken_at': 1, 'url': 'http://cdn/gone'}], str(tmp_path)))
    assert rows == [{'err': 'HTTP 403', 'pk': '9'}]
