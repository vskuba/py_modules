"""Тесты закачки `web_grab`: sniff по голове, путь в JSON, отказ странице — офлайн.

httpx.Client — кукла с таблицей «url → тело»; файлы пишутся в tmp_path, а
`file_check` работает по-настоящему: проверка «голова vs расширение» настоящая.
"""
from web_ import web_grab

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 40
JPG = b'\xff\xd8\xff' + b'1' * 40
HTML = b'<html><body>login wall</body></html>'


class _Client:
    """httpx.Client-подделка: таблица ответов, счётчик запросов."""

    def __init__(self, routes, calls=None, **kw):
        self.routes, self.calls = routes, calls

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url):
        if self.calls is not None:
            self.calls.append(url)
        return type('R', (), {'content': self.routes[url]})


def _patch(monkeypatch, routes, calls=None):
    monkeypatch.setattr(web_grab.httpx, 'Client',
                        lambda **kw: _Client(routes, calls))


# ————— чистая логика —————

def test_sniff_reads_real_magic_not_extension():
    """Тип по первым байтам; jpeg сдаётся как 'jpg', RIFF без WEBP — не webp."""
    assert web_grab._sniff(PNG) == 'png'
    assert web_grab._sniff(JPG) == 'jpg'
    assert web_grab._sniff(b'RIFF____WEBPVP8 ') == 'webp'
    assert web_grab._sniff(b'RIFF____AVI 00') == ''
    assert web_grab._sniff(b'{"a":1}') == 'json' and web_grab._sniff(b'  [1]') == 'json'
    assert web_grab._sniff(b'plain text') == ''


def test_cut_walks_dict_lists_and_wildcards():
    """Точечный путь: int-ключ — список, '*' — и по словарю, и по списку."""
    body = {'query': {'pages': {'777': {'imageinfo': [{'thumburl': 'http://i/1.jpg'}]}}}}
    assert web_grab._cut(body, 'query.pages.*.imageinfo.0.thumburl'.split('.')) \
        == ['http://i/1.jpg']    # после '*' хвост пути идёт по каждому элементу
    assert web_grab._cut({'a': 1, 'b': 2}, ['*']) == [1, 2]
    assert web_grab._cut({'a': {'x': [9]}}, ['a', 'x', '*']) == [9]


# ————— прогон закачки —————

def test_grab_saves_honest_png_with_brave_ua(tmp_path, monkeypatch):
    """Картинка: файл на месте, type по голове, UA браузерный, расширение проставлено."""
    seen_kw = {}

    def factory(**kw):
        seen_kw.update(kw)
        return _Client({'http://x/logo': PNG})
    monkeypatch.setattr(web_grab.httpx, 'Client', factory)

    [row] = web_grab.web_grab('http://x/logo', to=str(tmp_path))

    assert row['type'] == 'png' and row['why'] == ''
    assert (tmp_path / 'logo.png').read_bytes() == PNG
    assert row['file'].endswith('logo.png')
    assert seen_kw['headers']['User-Agent'].startswith('Mozilla/5.0 (X11')


def test_grab_refuses_page_instead_of_file(tmp_path, monkeypatch):
    """HTML вместо файла — отказ словами, на диске пусто: молчаливый .jpg — прошлый ад."""
    _patch(monkeypatch, {'http://x/pic.jpg': HTML})
    [row] = web_grab.web_grab('http://x/pic.jpg', to=str(tmp_path))
    assert row['file'] == '' and row['type'] == 'html'
    assert 'страница вместо файла' in row['why']
    assert list(tmp_path.iterdir()) == []


def test_grab_deletes_file_when_head_lies(tmp_path, monkeypatch):
    """Отдали мусор под .jpg — файл удалён, why от file_check, не «цел».  """
    _patch(monkeypatch, {'http://x/bad.jpg': b'not an image at all'})
    [row] = web_grab.web_grab('http://x/bad.jpg', to=str(tmp_path))
    assert row['file'] == '' and 'голова' in row['why']
    assert not (tmp_path / 'bad.jpg').exists()


def test_grab_expands_json_api_by_path_and_skips_the_json(tmp_path, monkeypatch):
    """JSON-ответ с --path разворачивается в ссылки; сам JSON на диск не едет."""
    api = (b'{"query": {"pages": {"1": {"imageinfo": [{"thumburl": '
           b'"http://cdn/a.png"}]}}}}')
    calls = []
    _patch(monkeypatch, {'http://x/api': api, 'http://cdn/a.png': PNG}, calls)

    rows = web_grab.web_grab(['http://x/api'], to=str(tmp_path),
                             path='query.pages.*.imageinfo.0.thumburl')

    assert calls == ['http://x/api', 'http://cdn/a.png']
    assert len(rows) == 1 and rows[0]['address'] == 'http://cdn/a.png'
    assert (tmp_path / 'a.png').is_file()
    assert not (tmp_path / 'api').exists()


def test_grab_keeps_json_file_when_no_path(tmp_path, monkeypatch):
    """Без path JSON — обычный ответ: кладётся как status.json, тип json."""
    _patch(monkeypatch, {'http://x/status': b'{"ok": true}'})
    [row] = web_grab.web_grab('http://x/status', to=str(tmp_path))
    assert row['type'] == 'json' and (tmp_path / 'status.json').is_file()


def test_grab_percent_name_is_unquoted(tmp_path, monkeypatch):
    """%20 в адресе — в имени пробел, а не литеральные `%20`."""
    _patch(monkeypatch, {'http://x/a%20b.png': PNG})
    [row] = web_grab.web_grab('http://x/a%20b.png', to=str(tmp_path))
    assert (tmp_path / 'a b.png').is_file() and row['file'].endswith('a b.png')
