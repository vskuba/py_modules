"""Тесты `osint_wiki` — офлайн: REST-выжимка и action-API на подставном httpx.

Проверяются представление перед фондом (UA), кодирование заголовка в url REST,
сборка параметров action-API (`exintro` только для вступления), разбор pages
и ошибки HTTP/сети.
"""
import httpx

import osint_.osint_wiki as wiki
from osint_.osint_wiki import osint_wiki_summary, osint_wiki_text

SUMMARY_JS = {
    'title': 'Ariete',
    'extract': 'Ariete is an Italian home appliance brand.',
    'content_urls': {'desktop': {'page': 'https://it.wikipedia.org/wiki/Ariete'}},
}


# ————— REST-выжимка —————

def test_summary_title_quoted_and_introduced(monkeypatch):
    """Пробелы → `_`, скобки остаются; фонд видит нескриптовый UA; поля разобраны."""
    get = _get(_Resp(SUMMARY_JS))
    _patch_summary(monkeypatch, get)
    res = osint_wiki_summary('it', 'Ariete (company)')
    assert get.calls[0]['url'] == ('https://it.wikipedia.org/api/rest_v1/page/summary'
                                   '/Ariete_(company)')
    assert get.calls[0]['headers'] is wiki.OSINT_WIKI_UA
    assert 'Mozilla' not in get.calls[0]['headers']['User-Agent']
    assert res == {'ok': True, 'title': 'Ariete',
                   'extract': 'Ariete is an Italian home appliance brand.',
                   'url': 'https://it.wikipedia.org/wiki/Ariete', 'error': ''}


def test_summary_without_content_urls_gives_empty_link(monkeypatch):
    """Нет ключа content_urls — пустая ссылка, а не падение."""
    _patch_summary(monkeypatch, _get(_Resp({'title': 'X', 'extract': 'e'})))
    assert osint_wiki_summary('ru', 'X')['url'] == ''


def test_summary_200_without_extract_is_not_ok(monkeypatch):
    """200 без `extract` (страница разрешает неоднозначность) — ok=False, ошибки нет."""
    _patch_summary(monkeypatch, _get(_Resp({'title': 'Ariete (chiarimenti)'})))
    res = osint_wiki_summary('it', 'Ariete')
    assert not res['ok'] and res['error'] == ''


def test_summary_reports_http_and_network_error(monkeypatch):
    """403 фонда — `HTTP 403`, ok=False; сетевой сбой — имя класса."""
    _patch_summary(monkeypatch, _get(_Resp({'message': 'denied'}, status=403)))
    res = osint_wiki_summary('it', 'Ariete')
    assert not res['ok'] and res['error'] == 'HTTP 403'

    _patch_summary(monkeypatch, _get(httpx.ConnectError('unreachable')))
    res = osint_wiki_summary('it', 'Ariete')
    assert not res['ok'] and res['error'] == 'ConnectError'


# ————— текст страницы —————

def test_text_intro_flag_drives_exintro(monkeypatch):
    """`intro=True` шлёт `exintro`, `intro=False` — нет; redirects/explaintext на месте."""
    pages = {'1': {'title': 'Ariete', 'extract': 'вступление'}}
    get = _get(_Resp({'query': {'pages': pages}}))
    _patch_text(monkeypatch, get)
    res = osint_wiki_text('ru', 'Ariete')
    params = get.calls[0]['params']
    assert params['exintro'] == '1' and params['redirects'] == '1'
    assert params['titles'] == 'Ariete' and params['explaintext'] == '1'
    assert res == {'ok': True, 'title': 'Ariete', 'text': 'вступление', 'error': ''}

    get2 = _get(_Resp({'query': {'pages': pages}}))
    _patch_text(monkeypatch, get2)
    osint_wiki_text('ru', 'Ariete', intro=False)
    assert 'exintro' not in get2.calls[0]['params']


def test_text_skips_empty_pages_and_reports_none(monkeypatch):
    """Страница без extract пропускается; из пустых pages — «пустая выжимка»."""
    pages = {'-1': {'missing': ''}, '7': {'title': 'Ariete', 'extract': 'весь текст'}}
    _patch_text(monkeypatch, _get(_Resp({'query': {'pages': pages}})))
    res = osint_wiki_text('ru', 'Ariete', intro=False)
    assert res == {'ok': True, 'title': 'Ariete', 'text': 'весь текст', 'error': ''}

    _patch_text(monkeypatch, _get(_Resp({'query': {'pages': {}}})))
    res = osint_wiki_text('ru', 'Нет такой')
    assert not res['ok'] and res['text'] == '' and res['error'] == 'пустая выжимка'


def test_text_network_error_reports_class(monkeypatch):
    _patch_text(monkeypatch, _get(httpx.ReadTimeout('slow')))
    res = osint_wiki_text('ru', 'X')
    assert not res['ok'] and res['error'] == 'ReadTimeout'


# ————— подставные —————


class _Resp:
    def __init__(self, js, status=200):
        self._js, self.status_code = js, status

    def json(self):
        return self._js


def _get(*replies):
    calls, seq = [], list(replies)

    def fake(url, params=None, headers=None, follow_redirects=False, timeout=None, **_):
        calls.append({'url': url, 'params': params or {}, 'headers': headers or {}})
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    fake.calls = calls
    return fake


def _patch_summary(monkeypatch, get):
    monkeypatch.setattr(wiki.httpx, 'get', get)


def _patch_text(monkeypatch, get):
    monkeypatch.setattr(wiki.httpx, 'get', get)
