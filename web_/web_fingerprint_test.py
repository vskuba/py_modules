"""Тесты отпечатка сайта `web_fingerprint`: карта маркеров и версия — офлайн.

httpx.AsyncClient подменён куклой: зонды приходят из словаря «путь → ответ»,
сети нет. Проверяется разбор: стек по маркерам, развилка версии OpenCart,
стопка leaks, слово «сбой» на упавшем зонде.
"""
import asyncio

import pytest

from web_ import web_fingerprint


class _Resp:
    def __init__(self, status=200, text='', headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


def _client(routes, record=None, raises=None):
    """AsyncClient-подделка: ответ по пути из `routes`; путь в `raises` — исключение."""
    def factory(**kw):
        class C:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, headers=None):
                path = url.split('site.example', 1)[-1] or '/'
                if record is not None:
                    record.append((url, (headers or {}).get('User-Agent')))
                if raises and path in raises:
                    raise raises[path]
                return routes[path]
        return C()
    return factory


def _run(url='https://site.example', **kw):
    return asyncio.run(web_fingerprint.web_fingerprint(url, **kw))


def test_wordpress_markers_build_stack_and_leaks(monkeypatch):
    """wp-json в теле и wp-content в robots: стек WordPress, leaks — не главная."""
    routes = {'/': _Resp(200, 'see /wp-json/ for api'),
              '/admin/': _Resp(404, ''),
              '/robots.txt': _Resp(200, 'wp-content/themes/x')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient', _client(routes))
    res = _run()
    assert res['engine'] == 'WordPress'
    assert res['entries'] == {'/': 200, '/admin/': res['entries']['/admin/'],
                              '/robots.txt': 200}
    assert res['leaks'] == ['/robots.txt']          # главная — не leak
    assert {e['marker'] for e in res['evidence']} == {'wp-json', 'wp-content'}


def test_marker_from_cookie_counts_and_ua_sent(monkeypatch):
    """Кука OCSESSID в заголовке — маркер так же силён, как в теле; UA шлём браузерный."""
    seen = []
    routes = {'/': _Resp(200, '', {'Set-Cookie': 'OCSESSID=abc'}),
              '/admin/': _Resp(404, ''), '/robots.txt': _Resp(404, '')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient',
                        _client(routes, record=seen))
    res = _run()
    assert res['engine'] == 'OpenCart'
    assert 'кука сессии OpenCart' in [e['why'] for e in res['evidence']]
    assert [u for u, _ in seen] and all(ua == 'Mozilla/5.0' for _, ua in seen)


def test_opencart_version_split_by_storage_probe(monkeypatch):
    """Версия OpenCart: без зонда /system/storage/ — 2.0–2.2, с живым — 2.3+/3."""
    routes = {'/': _Resp(200, 'index.php?route=common/home'),
              '/system/storage/': _Resp(404, '')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient', _client(routes))
    res = _run(probes=('/', '/system/storage/'))
    assert res['version'] == '2.0–2.2 (storage не виден)'
    # теперь storage-зонд отвечает — та же карта даёт другую ветку
    routes['/system/storage/'] = _Resp(200, 'index.php?route=install')
    res = _run(probes=('/', '/system/storage/'))
    assert res['version'] == '2.3+/3'


def test_header_marker_alone_leaves_engine_unknown(monkeypatch):
    """X-Powered-By — свидетельство, но не стек: движок остаётся '?'.  """
    routes = {p: _Resp(200, '', {'X-Powered-By': 'PHP/8.1'})
              for p in ('/', '/admin/', '/robots.txt')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient', _client(routes))
    res = _run()
    assert res['engine'] == '?' and res['stack'] == []
    assert res['evidence'] and res['evidence'][0]['marker'] == 'X-Powered-By'


def test_dead_probe_recorded_as_failure_not_status(monkeypatch):
    """Упавший зонд — «сбой: ConnectError» в entries,Leaks его не подхватывает."""
    import httpx
    routes = {'/': _Resp(200, ''), '/admin/': _Resp(301, '')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient',
                        _client(routes, raises={'/robots.txt': httpx.ConnectError('x')}))
    res = _run()
    assert res['entries']['/robots.txt'] == 'сбой: ConnectError'
    assert res['leaks'] == []           # 301 не leak, сбой — тем более


def test_url_trailing_slash_stripped_before_probing(monkeypatch):
    """База с хвостовым слэшем не рождает `//admin/` — зонды идут чистыми путями."""
    seen = []
    routes = {p: _Resp(200, '') for p in ('/', '/admin/', '/robots.txt')}
    monkeypatch.setattr(web_fingerprint.httpx, 'AsyncClient',
                        _client(routes, record=seen))
    _run(url='https://site.example/')
    assert all('//' not in u.split('site.example', 1)[-1] for u, _ in seen)
