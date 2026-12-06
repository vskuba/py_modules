"""Тесты `osint_keys` — офлайн: охота за ключами на подставном httpx.

Проверяются маски реестра `OSINT_KEYS` (значение из первой непустой группы),
дедуп, deep-режим (обход внешних `<script src>` с лимитом и urljoin), ошибки
сети и сборка строк в sweep.
"""
import httpx
import pytest

import osint_.osint_keys as keys
from osint_.osint_keys import osint_keys_harvest, osint_keys_sweep

SITEKEY_A = '6Lc' + 'A' * 21          # ≥20 символов [A-Za-z0-9_-]
SITEKEY_B = '6Lc' + 'B' * 21
GOOGLE_KEY = 'AIza' + 'a' * 35        # ровно 35 после AIza

PAGE = f'''<html><head>
<script src="https://www.google.com/recaptcha/api.js?render={SITEKEY_A}"></script>
</head><body>
<div data-sitekey="{SITEKEY_B}"></div>
<iframe src="https://maps.googleapis.com/maps/js?key={GOOGLE_KEY}"></iframe>
<script>dataLayer GTM-AB12CD push</script>
<script src="https://www.googletagmanager.com/gtag/js?id=G-ABC12345"></script>
<script>ga('create', 'UA-12345678-9');</script>
<script>fbq('init', '123456789012');</script>
<script>clarity('set', 'ab12cd34');</script>
<script src="https://static.hotjar.com/20/123456.js"></script>
<form action="https://forms.tilda.cc/forms/ab12cd-34ef56/submit"></form>
<script src="https://payment.privatbank.ua/p2ui/"></script>
<script>var shopId = "shop_42.ua";</script>
<script src="https://mc.yandex.ru/metrika/watch.js"></script>
<script>ttq.load("TT123456")</script>
</body></html>'''


# ————— маски и разбор —————

def test_harvest_finds_each_kind_with_its_value(monkeypatch):
    """Каждая маска реестра достаёт своё значение из разметки страницы."""
    _patch(monkeypatch, _get({'https://shop.example/cart': _Resp(PAGE)}))
    res = osint_keys_harvest('https://shop.example/cart')
    assert res['ok'] and res['error'] == ''
    found = res['found']
    assert set(found['recaptcha']) == {SITEKEY_A, SITEKEY_B}
    assert found['maps'] == [GOOGLE_KEY]
    assert found['gtm'] == ['GTM-AB12CD'] and found['ga4'] == ['G-ABC12345']
    assert found['ua'] == ['UA-12345678-9']
    assert found['fb_pixel'] == ['123456789012'] and found['clarity'] == ['ab12cd34']
    assert found['hotjar'] == ['123456'] and found['tiktok'] == ['TT123456']
    assert found['tilda_forms'] == ['ab12cd-34ef56']
    assert found['gateway'] == ['payment.privatbank.ua']
    assert found['merchant'] == ['shop_42.ua']
    # маска без группы — значением становится вся находка
    assert found['yandex_metrica'] == ['mc.yandex.ru/metrika/watch.js']
    assert res['sources'] == [{'url': 'https://shop.example/cart',
                               'kinds': sorted(found)}]


def test_harvest_dedups_repeated_values(monkeypatch):
    """Один и тот же ключ в трёх местах страницы — одна запись."""
    page = PAGE + f'<b>{PAGE}</b>'
    _patch(monkeypatch, _get({'https://shop.example/cart': _Resp(page)}))
    res = osint_keys_harvest('https://shop.example/cart')
    assert res['found']['gtm'] == ['GTM-AB12CD']
    assert len(res['sources']) == 1        # source — одна строка на страницу


def test_harvest_clean_page_is_not_found(monkeypatch):
    """Пустая в смысле ключей страница: ok=False, пустой found, без ошибки."""
    _patch(monkeypatch, _get({'https://plain.example/': _Resp('<html>ok</html>')}))
    res = osint_keys_harvest('https://plain.example/')
    assert not res['ok'] and res['found'] == {} and res['error'] == ''


@pytest.mark.xfail(strict=True,
                   reason='BUG: the hotjar mask expects static.hotjar.com/<digits>/<digits>, '
                          'but the canonical embed is static.hotjar.com/c/hotjar-<id>.js '
                          '(see Hotjar install docs), so real hotjar ids are never harvested')
def test_harvest_finds_hotjar_canonical_snippet(monkeypatch):
    """Штатный сниппет Hotjar `static.hotjar.com/c/hotjar-1234567.js?sv=6` — id в находках."""
    page = '<script async src="https://static.hotjar.com/c/hotjar-1234567.js?sv=6"></script>'
    _patch(monkeypatch, _get({'https://shop.example/': _Resp(page)}))
    res = osint_keys_harvest('https://shop.example/')
    assert res['found']['hotjar'] == ['1234567']


@pytest.mark.xfail(strict=True,
                   reason='BUG: the sentry mask requires @[a-z.]+/ before the project id, '
                          'but the documented DSN host is o<org-digits>.ingest.sentry.io, '
                          'so a canonical DSN never matches the digit part')
def test_harvest_finds_sentry_canonical_dsn(monkeypatch):
    """Штатный DSN `https://<key>@o123456.ingest.sentry.io/7890` — ключ в находках."""
    page = ('<script>Cfg.DSN = "https://' + 'a1b2c3d4e5f6a7b8c9d0e1f2a3'
            '@o123456.ingest.sentry.io/7890";</script>')
    _patch(monkeypatch, _get({'https://shop.example/': _Resp(page)}))
    res = osint_keys_harvest('https://shop.example/')
    assert res['found']['sentry'] == ['a1b2c3d4e5f6a7b8c9d0e1f2a3']


# ————— deep-режим —————

def test_deep_scans_scripts_resolved_from_page_url(monkeypatch):
    """Deep: внешние скрипты (в т.ч. относительные) обходятся по одному разу,
    ключи из них записаны на url скрипта (urljoin от финального url страницы)."""
    page = ('<html><head>'
            '<script src="/app.js"></script><script src="/app.js"></script>'
            '<script src="js/b.js"></script>'
            '<script src="https://cdn.other/z.js"></script>'
            '</head></html>')
    get = _get({
        'http://shop.example/start': _Resp(page, url='https://shop.example/cart'),
        'https://shop.example/app.js': _Resp(f'var x="{GOOGLE_KEY}"'),
        'https://shop.example/js/b.js': _Resp('GTM-SC2RIP'),
        'https://cdn.other/z.js': _Resp('пусто'),
    })
    _patch(monkeypatch, get)
    res = osint_keys_harvest('http://shop.example/start', deep=True)
    assert res['found'] == {'maps': [GOOGLE_KEY], 'gtm': ['GTM-SC2RIP']}
    assert {'url': 'https://shop.example/js/b.js', 'kinds': ['gtm']} in res['sources']
    assert {'url': 'https://shop.example/app.js', 'kinds': ['maps']} in res['sources']
    # каждый скрипт — ровно одна загрузка, дубль /app.js не зовётся дважды
    fetched = [c['url'] for c in get.calls[1:]]
    assert fetched == ['https://shop.example/app.js', 'https://shop.example/js/b.js',
                       'https://cdn.other/z.js']


def test_deep_caps_scripts_at_registry_limit(monkeypatch):
    """Больше `OSINT_KEYS_DEEP_MAX` скриптов — обходятся только первые N."""
    srcs = ''.join(f'<script src="/s{n}.js"></script>' for n in range(14))
    table = {'https://shop.example/': _Resp(f'<html>{srcs}</html>')}
    table |= {f'https://shop.example/s{n}.js': _Resp('') for n in range(14)}
    get = _get(table)
    _patch(monkeypatch, get)
    osint_keys_harvest('https://shop.example/', deep=True)
    # 1 загрузка страницы + лимит deep
    assert len(get.calls) == 1 + keys.OSINT_KEYS_DEEP_MAX


def test_deep_unreachable_script_is_skipped(monkeypatch):
    """Скрипт, упавший по сети, пропускается — остальные всё равно обойдены."""
    page = '<html><script src="/dead.js"></script><script src="/live.js"></script></html>'
    _patch(monkeypatch, _get({
        'https://shop.example/': _Resp(page),
        'https://shop.example/dead.js': httpx.ConnectError('dead'),
        'https://shop.example/live.js': _Resp('GTM-LIVE1'),
    }))
    res = osint_keys_harvest('https://shop.example/', deep=True)
    assert res['found']['gtm'] == ['GTM-LIVE1']


# ————— ошибки и пачка —————

def test_harvest_network_error_reports_class(monkeypatch):
    """Сбой загрузки страницы — ok=False, found пуст, ошибка — имя класса."""
    get = _get({})
    get.always = httpx.ConnectError('unreachable')
    _patch(monkeypatch, get)
    res = osint_keys_harvest('https://gone.example/')
    assert not res['ok'] and res['found'] == {} and res['error'] == 'ConnectError'


def test_sweep_one_row_per_url(monkeypatch):
    """Sweep: строка на каждый url, ошибки построчно, ok — если нашлось хоть где-то."""
    calls = []

    def fake_harvest(url, *, deep, timeout):
        calls.append(url)
        if 'gone' in url:
            return {'url': url, 'found': {}, 'error': 'ConnectError'}
        return {'url': url, 'found': {'gtm': ['GTM-OK']}, 'error': ''}

    monkeypatch.setattr(keys, 'osint_keys_harvest', fake_harvest)
    res = osint_keys_sweep(['https://gone.example/', 'https://ok.example/'])
    assert calls == ['https://gone.example/', 'https://ok.example/']
    assert res['ok'] is True
    assert res['rows'] == [{'url': 'https://gone.example/', 'found': {}, 'error': 'ConnectError'},
                           {'url': 'https://ok.example/', 'found': {'gtm': ['GTM-OK']}, 'error': ''}]


# ————— подставные —————


class _Resp:
    def __init__(self, text, url=''):
        self.text, self.url = text, url


def _get(table):
    """Маршрутизация по точному url; нет в таблице — KeyError (значит, зря позвали)."""
    calls = []

    def fake(url, headers=None, follow_redirects=False, timeout=None, **_):
        calls.append({'url': url})
        if getattr(fake, 'always', None):
            raise fake.always
        item = table[url]
        if isinstance(item, Exception):
            raise item
        if not item.url:
            item.url = url
        return item

    fake.calls = calls
    return fake


def _patch(monkeypatch, get):
    monkeypatch.setattr(keys.httpx, 'get', get)
