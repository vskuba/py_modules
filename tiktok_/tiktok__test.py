"""Тесты `tiktok_`: числа TikTok, oembed-проверка ручек, разбор страниц поиска и профиля — офлайн.

Сеть и контейнер-браузер подставные: `urlopen` и `browser_http_*` заменены, а страница профиля
идёт очередью снимков, где второй заход проходит капчу. На живом TikTok
модуль из тестов не зовётся. Разбор текста и чисел — настоящий, подставлены только транспорт и страницы.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

import tiktok_.tiktok_ as tiktok

PROFILE_URL = 'https://www.tiktok.com/@naoami'
SEARCH_URL = 'https://www.tiktok.com/search/user?q=naoami'


# ————— числа с K/M —————

def test_num_plain_ints_and_suffixes():
    """Целиком: целые, запятая-разделитель, K и M в любом регистре, пустое — нуль."""
    assert tiktok._num('234') == 234
    assert tiktok._num('1,234') == 1234
    assert tiktok._num('2K') == 2_000
    assert tiktok._num('3M') == 3_000_000
    assert tiktok._num('2k') == 2_000
    assert tiktok._num('') == 0
    assert tiktok._num('  7  ') == 7


def test_num_by_pattern_picks_the_counter():
    """Число по шаблону: счётчик берётся из строки перед словом."""
    assert tiktok._num('x 24 Followers', r'([\d.,KM]+)\s*Followers') == 24


@pytest.mark.xfail(strict=True, reason='BUG: _num снимает точку раньше, чем читает суффикс: '
                                        '«24.5K» даёт 245000 вместо 24500 — вдесятеро больше')
def test_num_decimal_with_suffix():
    """«24.5K» — это 24 500 подписчиков, а не 245 000."""
    assert tiktok._num('24.5K') == 24_500


@pytest.mark.xfail(strict=True, reason='BUG: _num без совпадения с шаблоном подставляет вместо '
                                        'числа весь текст и падает ValueError вместо нуля')
def test_num_pattern_miss_returns_zero():
    """Нет совпадения с шаблоном — счётчика на странице нет, а не страница сломалась."""
    assert tiktok._num('no digits here', r'([\d.,KM]+)\s*Followers') == 0


# ————— tiktok_exists: oembed без браузера —————

class _Resp:
    """Ответ urlopen-подделки: один read и протокол контекст-менеджера."""

    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _urlopen(by_handle):
    """Подделка urlopen: по ручке — тело ответа или бросаемое исключение."""
    seen = []

    def fake(req, timeout=None):
        seen.append(req)
        h = urllib.parse.unquote(req.full_url).split('/@')[-1]
        got = by_handle[h]
        if isinstance(got, Exception):
            raise got
        return _Resp(got)

    fake.seen = seen
    return fake


def _http_error(code):
    return urllib.error.HTTPError('https://www.tiktok.com', code, 'err', {}, None)


def test_exists_alive_dead_and_nameless(monkeypatch):
    """200 с author_name — жив, 400 — нет, 200 без имени — тоже нет."""
    monkeypatch.setattr(urllib.request, 'urlopen', _urlopen({
        'alive': json.dumps({'author_name': 'Alive Person'}).encode(),
        'dead': _http_error(400),
        'nameless': json.dumps({'version': 'v1'}).encode(),
    }))
    assert tiktok.tiktok_exists(['alive', 'dead', 'nameless']) == \
        {'alive': True, 'dead': False, 'nameless': False}


def test_exists_says_nothing_when_not_asked(monkeypatch):
    """461 и таймаут — «не спросили»: таких ручек в ответе нет, отсутствие ≠ неизвестность."""
    monkeypatch.setattr(urllib.request, 'urlopen', _urlopen({
        'rate_limited': _http_error(461),
        'silent': TimeoutError('timeout'),
    }))
    assert tiktok.tiktok_exists(['rate_limited', 'silent']) == {}


def test_exists_asks_oembed_with_encoded_url_and_ua(monkeypatch):
    """Запрос: oembed с полностью закодированным url чужой ручки и браузерным User-Agent."""
    fake = _urlopen({'a.b_c': json.dumps({'author_name': 'x'}).encode()})
    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    tiktok.tiktok_exists(['a.b_c'])
    [req] = fake.seen
    assert req.full_url == 'https://www.tiktok.com/oembed?url=' \
        'https%3A%2F%2Fwww.tiktok.com%2F%40a.b_c'
    assert req.get_header('User-agent') == tiktok.TIKTOK_UA


# ————— браузер-подделка —————

class _Browser:
    """Браузер-подделка: по url очередь текстов; goto листает, wait читает следующий."""

    def __init__(self, pages, raise_on=None):
        self.pages = {u: list(t) for u, t in pages.items()}
        self.raise_on = raise_on
        self.cur = ''
        self.visited = []
        self.closed = False

    def open(self, *args, **kwargs):
        return 'sid'

    def close(self, sid):
        self.closed = True

    def goto(self, sid, url, *rest):
        self.visited.append(url)
        if self.raise_on == url:
            raise RuntimeError('навигация упала')
        self.cur = url

    def wait(self, sid, contains, **kwargs):
        queue = self.pages.get(self.cur, [])
        return {'text': queue.pop(0) if len(queue) > 1 else (queue[0] if queue else '')}


def _fake_browser(monkeypatch, browser):
    monkeypatch.setattr(tiktok, 'browser_http_open', browser.open)
    monkeypatch.setattr(tiktok, 'browser_http_goto', browser.goto)
    monkeypatch.setattr(tiktok, 'browser_http_wait', browser.wait)
    monkeypatch.setattr(tiktok, 'browser_http_close', browser.close)


def _row(alt, name, handle, followers, likes=None):
    """Строка карточки поиска ровно тем текстом, каким её отдаёт страница."""
    tail = f'\n·\n{likes}\nLikes' if likes else '\nFollowing 10'
    return f'![Avatar for {alt}]\n{name}\n{handle}\n{followers}\nFollowers{tail}\n'


# ————— tiktok_search: разбор выдачи —————

def test_search_parses_rows_and_dedups_case_insensitively(monkeypatch):
    """Карточки читаются из текста: счётчики разобраны, повтор ручки в другом регистре — один раз."""
    text = (_row('naoami', 'Nao Ami', '@naoami', '5678', likes='999')
            + _row('bob', 'Bob', '@bob', '2K')
            + _row('NAOAMI', 'Nao Ami', '@NAOAMI', '1'))
    _fake_browser(monkeypatch, _Browser({'https://www.tiktok.com/search/user?q=kyiv': [text]}))
    assert tiktok.tiktok_search('kyiv') == [
        {'handle': 'naoami', 'name': 'Nao Ami', 'followers': 5678, 'likes': 999},
        {'handle': 'bob', 'name': 'Bob', 'followers': 2000, 'likes': 0},
    ]


def test_search_page_without_rows_is_empty_list(monkeypatch):
    """Ни одной карточки (текста нет вовсе) — пустой список, не падение."""
    _fake_browser(monkeypatch, _Browser({'https://www.tiktok.com/search/user?q=zz': [None]}))
    assert tiktok.tiktok_search('zz') == []


def test_search_closes_browser_when_navigation_fails(monkeypatch):
    """Упавший goto не оставляет висячую сессию: close обязано пройти в finally."""
    br = _Browser({}, raise_on='https://www.tiktok.com/search/user?q=kyiv')
    _fake_browser(monkeypatch, br)
    with pytest.raises(RuntimeError):
        tiktok.tiktok_search('kyiv')
    assert br.closed is True


# ————— tiktok_profile: карточка и обход капчи —————

def test_profile_reads_names_and_counters(monkeypatch):
    """Страница профиля: имя и био из ## -заголовков, три счётчика разобраны."""
    page = ('## Nao Ami\n## kyiv photographer\n'
            '1,234 Followers\n987 Following\n45 videos\nlikes here')
    _fake_browser(monkeypatch, _Browser({PROFILE_URL: [page]}))
    assert tiktok.tiktok_profile('naoami') == {
        'handle': 'naoami', 'found': True, 'name': 'Nao Ami', 'bio': 'kyiv photographer',
        'followers': 1234, 'following': 987, 'videos': 45}


def test_profile_without_videos_says_zero(monkeypatch):
    """«has not published» — счётчик роликов нуль, что бы там ни написано рядом."""
    page = '## Ann\n## bio\n321 Followers\n9 Following\nShe has not published any videos yet'
    _fake_browser(monkeypatch, _Browser({PROFILE_URL: [page]}))
    assert tiktok.tiktok_profile('naoami')['videos'] == 0


def test_profile_captcha_both_ways_reports_not_found(monkeypatch):
    """Ни прямо, ни из поиска страница не открылась — found False, сессия погашена."""
    br = _Browser({PROFILE_URL: ['Slider captcha'], SEARCH_URL: ['']})
    _fake_browser(monkeypatch, br)
    assert tiktok.tiktok_profile('naoami') == {'handle': 'naoami', 'found': False}
    assert SEARCH_URL in br.visited          # обход через поиск был
    assert br.closed is True


@pytest.mark.xfail(strict=True, reason='BUG: tiktok_profile после обхода капчи разбирает '
                                        'старый снимок, а не открывшийся профиль: поля пустые')
def test_profile_after_captcha_bypass_parses_the_unlocked_page(monkeypatch):
    """Капча пропущена из поиска — карточка обязана быть с REAL -профиля, а не с пустоты до неё."""
    br = _Browser({PROFILE_URL: ['', '## Real Name\n## bio\n42 Followers\n3 Following\n5 videos'],
                   SEARCH_URL: ['Followers']})
    _fake_browser(monkeypatch, br)
    result = tiktok.tiktok_profile('naoami')
    assert result['found'] is True
    assert result['name'] == 'Real Name' and result['followers'] == 42


# ————— CLI —————

def test_main_exists_prints_alive_and_dead(monkeypatch, capsys):
    """exists: по строке на ручку, «жив»/«нет»."""
    monkeypatch.setattr(tiktok, 'tiktok_exists', lambda hs: {hs[0]: True, hs[1]: False})
    assert tiktok.tiktok_main(['exists', 'one', 'two']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith('one') and 'жив' in lines[0]
    assert lines[1].startswith('two') and 'нет' in lines[1]


def test_main_search_prints_candidates(monkeypatch, capsys):
    """search: строка кандидата с ручкой, именем и подписчиками."""
    monkeypatch.setattr(tiktok, 'tiktok_search', lambda *a: [
        {'handle': 'ann', 'name': 'Ann L', 'followers': 5000, 'likes': 0}])
    assert tiktok.tiktok_main(['search', 'kyiv']) == 0
    out = capsys.readouterr().out
    assert '@ann' in out and 'Ann L' in out and '5000' in out and 'подп.' in out


def test_main_search_forwards_proxy_and_browser(monkeypatch):
    """Флаги search доходят до модуля в порядке query, proxy, browser."""
    calls = []
    monkeypatch.setattr(tiktok, 'tiktok_search', lambda *a: calls.append(a) or [])
    tiktok.tiktok_main(['search', 'q', '--proxy', 'http://p:3128', '--browser', 'http://b:8000'])
    assert calls == [('q', 'http://p:3128', 'http://b:8000')]


def test_main_profile_prints_json_with_unicodes(monkeypatch, capsys):
    """profile: карточка целиком в JSON, кириллица — живым текстом, не экранированными байтами."""
    monkeypatch.setattr(tiktok, 'tiktok_profile',
                        lambda h, p='', b='': {'handle': h, 'found': True, 'bio': 'київ'})
    assert tiktok.tiktok_main(['profile', 'naoami']) == 0
    assert json.loads(capsys.readouterr().out) == {'handle': 'naoami', 'found': True,
                                                   'bio': 'київ'}


def test_main_without_command_exits(monkeypatch):
    """Ни одной подкоманды — argparse прекращает процесс, а не молча печатает ноль."""
    with pytest.raises(SystemExit):
        tiktok.tiktok_main([])
