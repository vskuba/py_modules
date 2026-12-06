"""Тесты `insta_`: разбор карточки профиля из дампа, счётчики за стеной, осмотр и загрузка — офлайн.

Сети нет: страница подставляется через `_page`, а `web_insta_posts`/`web_insta_download` —
через monkeypatch. Проверяется настоящее решение модуля: какие поля берутся из дампа,
окно вокруг счётчиков, значения по умолчанию на login-стенке, нарезка медиа по `limit`
и построение URL crawler-запроса в `_page`.
"""
import asyncio
import json
import pytest
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

import insta_.insta_ as insta_mod
import web_.web_insta as web_insta_mod
from web_.web_insta import WEB_INSTA_UA

INSTA_FILE = str(Path(insta_mod.__file__).resolve())


# ————— карточка профиля —————

def test_profile_reads_card_fields_from_dump(monkeypatch):
    """Все поля карточки из поларис-дампа: имя, био, счётчики числами, приватность."""
    monkeypatch.setattr(insta_mod, '_page', _stub_page(_dump_html(following=377)))
    card = asyncio.run(insta_mod.insta_profile('https://www.instagram.com/nasa/'))
    assert card == {'username': 'nasa', 'full_name': 'NASA', 'biography': 'Space',
                    'follower_count': 83_000_000, 'following_count': 377,
                    'is_private': False, 'pk': '1234567890'}


def test_profile_unescapes_full_name_and_biography(monkeypatch):
    """Экраны дампа (`\u2014`, `\n`, `\"`) доезжают в карточку раскодированными, а не слэшами."""
    html = ('{"username":"nasa","full_name":"NASA \\u0026 Space\\\"X","biography":"Sticks \\u2014 '
            'launches\\nand landings","follower_count":42,"following_count":7,'
            '"is_private":false,"pk":"777000111"}')
    monkeypatch.setattr(insta_mod, '_page', _stub_page(html))
    card = asyncio.run(insta_mod.insta_profile('nasa'))
    assert card['full_name'] == 'NASA & Space"X'
    assert card['biography'] == 'Sticks — launches\nand landings'


def test_profile_ignores_usernames_far_from_counters(monkeypatch):
    """Окно ±3000 вокруг follower_count: `username` первого поста в дамп карточку не подменяет."""
    decoy = '"username":"early_author","full_name":"First Post Author",'
    html = decoy + 'x' * 4200 + _dump_html()
    monkeypatch.setattr(insta_mod, '_page', _stub_page(html))
    card = asyncio.run(insta_mod.insta_profile('nasa'))
    assert card['username'] == 'nasa' and card['full_name'] == 'NASA'
    assert 'early_author' not in card.values()


def test_profile_without_counters_falls_back_to_whole_page(monkeypatch):
    """Счётчиков в дампе нет — окно равно всей странице: username и is_private всё равно находятся."""
    html = '"pk":"555000111","username":"nasa","full_name":"NASA","is_private":true'
    monkeypatch.setattr(insta_mod, '_page', _stub_page(html))
    card = asyncio.run(insta_mod.insta_profile('nasa'))
    assert card['username'] == 'nasa'
    assert card['is_private'] is True
    assert card['follower_count'] == 0 and card['following_count'] == 0


def test_profile_login_wall_gives_empty_card(monkeypatch):
    """Страница-заглушка без дампа: пустые строки и нули, а не выдумка и не KeyError."""
    html = '<html><title>Login • Instagram</title><body>Log in to see photos</body></html>'
    monkeypatch.setattr(insta_mod, '_page', _stub_page(html))
    card = asyncio.run(insta_mod.insta_profile('nasa'))
    assert card == {'username': '', 'full_name': '', 'biography': '', 'follower_count': 0,
                    'following_count': 0, 'is_private': False, 'pk': ''}


def test_profile_is_private_only_true_is_true(monkeypatch):
    """`is_private` — булев флаг из строки дампа: `false` обязан читаться как False, а не как непустая строка."""
    monkeypatch.setattr(insta_mod, '_page', _stub_page(_dump_html(private=True)))
    assert asyncio.run(insta_mod.insta_profile('nasa'))['is_private'] is True


# ————— счётчики за стеной —————

def test_followers_returns_count_not_list(monkeypatch):
    """Подписчики анониму — только число: `users` пуст, `wall` поднят, username из карточки."""
    monkeypatch.setattr(insta_mod, '_page', _stub_page(_dump_html()))
    res = asyncio.run(insta_mod.insta_followers('nasa'))
    assert res == {'username': 'nasa', 'count': 83_000_000, 'users': [], 'wall': True}


def test_following_returns_count_not_list(monkeypatch):
    """Подписки профиля — та же стена: счётчик following_count, имён нет."""
    monkeypatch.setattr(insta_mod, '_page', _stub_page(_dump_html(following=377)))
    res = asyncio.run(insta_mod.insta_following('nasa'))
    assert res == {'username': 'nasa', 'count': 377, 'users': [], 'wall': True}


# ————— осмотр и загрузка —————

def test_look_reports_total_and_trims_media_by_limit(monkeypatch):
    """`insta_look`: total — по всему списку, `limit` режет только переносимую часть; limit=0 — все."""
    media = [{'pk': str(i), 'taken_at': i, 'url': f'u{i}', 'w': 1, 'h': 1} for i in range(5)]
    monkeypatch.setattr(insta_mod, '_page', _stub_page(_dump_html()))
    monkeypatch.setattr(insta_mod, 'web_insta_posts', _stub_posts(media))
    trimmed = asyncio.run(insta_mod.insta_look('nasa', limit=2))
    assert trimmed['media_total'] == 5 and trimmed['media'] == media[:2]
    assert trimmed['profile']['username'] == 'nasa'
    whole = asyncio.run(insta_mod.insta_look('nasa'))
    assert whole['media'] == media and whole['media_total'] == 5


def test_pull_downloads_sliced_media_into_out(monkeypatch):
    """`insta_pull`: в загрузку уходит нарезанный `limit` список, каталог и возврат — как у web_insta."""
    media = [{'pk': str(i), 'taken_at': i, 'url': f'u{i}', 'w': 1, 'h': 1} for i in range(3)]
    seen = {}
    monkeypatch.setattr(insta_mod, 'web_insta_posts', _stub_posts(media))
    monkeypatch.setattr(insta_mod, 'web_insta_download', _stub_download(seen))
    got = asyncio.run(insta_mod.insta_pull('nasa', '/tmp/dest', limit=2))
    assert seen['media'] == media[:2] and seen['out'] == '/tmp/dest'
    assert got == [{'file': 'a.jpg', 'pk': '1'}]
    asyncio.run(insta_mod.insta_pull('nasa', '/tmp/dest'))
    assert seen['media'] == media   # limit=0 — ничего не отрезано


# ————— страница глазами краулера —————

def test_page_builds_crawler_url_and_ua_for_bare_username(monkeypatch):
    """`@имя` превращается в адрес профиля, запрос идёт под Googlebot, без прокси — proxy=None."""
    fake, calls = _fake_httpx(_dump_html())
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    html = asyncio.run(insta_mod._page('nasa/', ''))
    assert html == _dump_html()
    assert calls[0][1]['headers']['User-Agent'] == WEB_INSTA_UA
    assert calls[0][1]['proxy'] is None
    assert calls[1][1] == 'https://www.instagram.com/nasa/'


def test_page_keeps_full_url_and_forwards_proxy(monkeypatch):
    """Полная ссылка не переделывается, socks-прокси доезжает до клиента."""
    fake, calls = _fake_httpx('<html/>')
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    asyncio.run(insta_mod._page('https://www.instagram.com/nasa/', proxy='socks5://127.0.0.1:1080'))
    assert calls[1][1] == 'https://www.instagram.com/nasa/'
    assert calls[0][1]['proxy'] == 'socks5://127.0.0.1:1080'


def test_page_raises_on_http_error(monkeypatch):
    """404/6xx от Instagram — наружу HTTPStatusError, а не текст заглушки."""
    fake, _ = _fake_httpx('<html/>', status=404)
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(insta_mod._page('nasa', ''))


def test_profile_propagates_http_error(monkeypatch):
    """Стена по HTTP не превращается в пустую карточку: ошибка видна вызывающему."""
    fake, _ = _fake_httpx('<html/>', status=429)
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(insta_mod.insta_profile('nasa'))


# ————— CLI —————

def test_cli_profile_prints_card_json(monkeypatch, capsys):
    """`--what profile` — карточка целиком в stdout одним JSON, без похода за медиа."""
    fake, _ = _fake_httpx(_dump_html())
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    monkeypatch.setattr(sys, 'argv', ['insta_', 'nasa', '--what', 'profile'])
    runpy.run_path(INSTA_FILE, run_name='__main__')
    card = json.loads(capsys.readouterr().out)
    assert card['username'] == 'nasa' and card['follower_count'] == 83_000_000


def test_cli_followers_prints_wall_count(monkeypatch, capsys):
    """`--what followers` — счётчик со стеной, тот же контракт, что у функции."""
    fake, _ = _fake_httpx(_dump_html())
    monkeypatch.setitem(sys.modules, 'httpx', fake)
    monkeypatch.setattr(sys, 'argv', ['insta_', 'nasa', '--what', 'followers'])
    runpy.run_path(INSTA_FILE, run_name='__main__')
    res = json.loads(capsys.readouterr().out)
    assert res == {'username': 'nasa', 'count': 83_000_000, 'users': [], 'wall': True}


def test_cli_out_reports_downloaded_and_errors(monkeypatch, capsys, tmp_path):
    """`--out … --limit 2` — пополам с отсечкой: в счётчик идут удачные и ошибочные строки манифеста."""
    media = [{'pk': str(i), 'taken_at': i, 'url': f'u{i}', 'w': 1, 'h': 1} for i in range(3)]
    seen = {}
    monkeypatch.setattr(web_insta_mod, 'web_insta_posts', _stub_posts(media))
    monkeypatch.setattr(web_insta_mod, 'web_insta_download',
                        _stub_download(seen, extra_err=True))
    monkeypatch.setattr(sys, 'argv', ['insta_', 'nasa', '--out', str(tmp_path), '--limit', '2'])
    runpy.run_path(INSTA_FILE, run_name='__main__')
    out = capsys.readouterr().out
    assert 'скачано: 1, ошибок: 1' in out
    assert seen['media'] == media[:2] and seen['out'] == str(tmp_path)


# ————— подставные —————

def _dump_html(username='nasa', full_name='NASA', biography='Space', followers=83_000_000,
               following=0, private=False, pk='1234567890'):
    """Кусок поларис-дампа страницы профиля: поля карточки рядом с follower_count."""
    return ('{"props":{"x":['
            f'"pk":"{pk}","username":"{username}","full_name":"{full_name}",'
            f'"biography":"{biography}",'
            f'"follower_count":{followers},"following_count":{following},'
            f'"is_private":{"true" if private else "false"}'
            ']}}')


def _stub_page(html):
    """Страница-подделка вместо `_page`: дамп отдаётся без сети, url не смотрим."""
    async def page(url, proxy=''):
        return html
    return page


def _stub_posts(media):
    """`web_insta_posts`-подделка: тот же список медиа на любой профиль."""
    async def posts(url):
        return list(media)
    return posts


def _stub_download(seen, extra_err=False):
    """`web_insta_download`-подделка: помнит, что и куда качали; сеть и диск не трогает."""
    async def download(media, out, concurrency=6):
        seen['media'], seen['out'] = media, out
        rows = [{'file': 'a.jpg', 'pk': '1'}]
        if extra_err:
            rows.append({'err': 'HTTP 403', 'pk': '2'})
        return rows
    return download


def _fake_httpx(text='', status=200):
    """Модуль-подделка httpx: одна страница на любой запрос, всё движение — в список calls."""
    calls = []

    class _Resp:
        def __init__(self, url):
            self.url, self.text, self.status_code = url, text, status

        def raise_for_status(self):
            if self.status_code >= 400:
                req = httpx.Request('GET', self.url)
                raise httpx.HTTPStatusError('wall', request=req,
                                            response=httpx.Response(self.status_code, request=req))

    class _Client:
        def __init__(self, timeout=None, follow_redirects=None, proxy=None, headers=None):
            calls.append(('init', {'proxy': proxy, 'headers': headers}))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            calls.append(('get', url))
            return _Resp(url)

    return SimpleNamespace(AsyncClient=_Client), calls
