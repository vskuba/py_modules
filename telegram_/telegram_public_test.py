"""Тесты `telegram_public`: разбор превью `t.me/s/<channel>` — офлайн, сеть подменена.

`httpx.get` подменён записывателем: адрес, пагинация и разбор шапки/ленты
остаются модульными — регулярки, очистка HTML, часы в UTC и ветки отказов.
Живого `t.me` тест не трогает вовсе.
"""
import pytest

import telegram_.telegram_public as m
from http_.http_mock import http_mock_guard


@pytest.fixture(autouse=True)
def _no_outside_http():
    """Сторож наружу на весь тест: подмена `httpx.get` забыта — тест красный."""
    with http_mock_guard():
        yield


class _Response:
    def __init__(self, text='', status_code=200):
        self.text = text
        self.status_code = status_code


class _Get:
    """`httpx.get` из очереди страниц; адреса и params записаны по порядку."""

    def __init__(self, pages=(), error=None):
        self.pages = list(pages)
        self.error = error
        self.calls = []

    def __call__(self, url, params=None, **over):
        self.calls.append({'url': url, **(params or {})})
        if self.error:
            raise self.error
        page = self.pages.pop(0) if self.pages else ''
        return page if isinstance(page, _Response) else _Response(page)


_INFO_PAGE = '''
<meta property="og:title" content="Durov">
<meta property="og:description" content="Posts &amp; links">
<span class="counter_value">12\u2009345</span><span class="counter_type">subscribers</span>
<div class="tgme_widget_message_service_text">May 1, 2019</div>
'''

_POST = '''<div class="tgme_widget_message" data-post="durov/{n}" dir="auto">
<div class="tgme_widget_message_meta"><time datetime="{ts}">12:00</time></div>
<div class="tgme_widget_message_text js-message_text" dir="auto">Привет<br>мир
<a href="https://t.me/durov">t.me/durov</a> <a href="https://x.io/a">read</a> @durov
</div></div>'''

_FEED = ('<div>' + _POST.format(n=101, ts='2024-05-01T12:00:00+00:00') + '</div>'
         '<div>' + _POST.format(n=102, ts='2024-05-02T15:30:00+03:00') + '</div>'
         '<a href="/s/durov?before=101">Next</a>')


# ————— шапка канала —————

def test_info_reads_title_description_and_counter(monkeypatch):
    """Описание из og-меты, счётчик — числом: тонкий пробел и неразрывный не ломают счёт."""
    monkeypatch.setattr(m.httpx, 'get', _Get([_INFO_PAGE]))

    info = m.telegram_public_info('durov')

    assert info['ok'] is True and info['error'] == '' and info['channel'] == 'durov'
    assert info['title'] == 'Durov' and info['description'] == 'Posts & links'
    assert info['subscribers'] == 12345


@pytest.mark.xfail(strict=True,
                   reason='BUG: жадующее `[^<]*` перед датой съедает начало месяца — '
                          'плашка «May 1, 2019» приезжает обрезанной `y 1, 2019`')
def test_info_plaque_keeps_whole_month_name(monkeypatch):
    """Дата заведения из служебной плашки обязана приезжать целиком."""
    page = ('<div class="tgme_channel_info">x</div>'
            '<div class="tgme_widget_message_service_text">May 1, 2019</div>')
    monkeypatch.setattr(m.httpx, 'get', _Get([page]))

    assert m.telegram_public_info('x')['created'] == 'May 1, 2019'


def test_info_counter_with_plain_space_and_members_word(monkeypatch):
    """`member(s)` вместо `subscriber(s)` и обычный пробел — счётчик тот же."""
    page = ('<div class="tgme_channel_info">x</div>'
            '<span class="counter_value">9 000</span>'
            '<span class="counter_type">members</span>')
    monkeypatch.setattr(m.httpx, 'get', _Get([page]))

    assert m.telegram_public_info('x')['subscribers'] == 9000


def test_info_without_counter_or_plaque_is_still_ok(monkeypatch):
    """Ни счётчика, ни плашки — `ok`, поля пустые: это не отказ, страница такая."""
    monkeypatch.setattr(m.httpx, 'get', _Get(['<div class="tgme_channel_info">x</div>']))

    info = m.telegram_public_info('x')

    assert info['ok'] is True and info['subscribers'] is None and info['created'] == ''


@pytest.mark.xfail(strict=True,
                   reason='BUG: запятая в счётчике (английская форма `12,345`) не снимается — '
                          'шаблон счётчика её допускает, а int() падает на ValueError')
def test_info_counter_with_comma_separator(monkeypatch):
    """Регулярка счётчика допускает запятую — значит `12,345` обязан стать числом, а не падать."""
    page = ('<span class="counter_value">12,345</span>'
            '<span class="counter_type">subscribers</span>')
    monkeypatch.setattr(m.httpx, 'get', _Get([page]))

    assert m.telegram_public_info('x')['subscribers'] == 12345


def test_info_sends_name_only_and_no_params(monkeypatch):
    """Ссылка целиком и `@имя` сворачиваются в имя канала; `before=0` в запрос не идёт."""
    got = _Get([_INFO_PAGE])
    monkeypatch.setattr(m.httpx, 'get', got)

    m.telegram_public_info('https://t.me/s/durov/')
    m.telegram_public_info('@durov')

    assert [c['url'] for c in got.calls] == [m.TG_S + 'durov'] * 2
    assert all(set(c) == {'url'} for c in got.calls)


def test_info_http_status_becomes_error_not_exception(monkeypatch):
    """Не 200 — ответ с `ok=False` и статусом внутри, без исключения наружу."""
    monkeypatch.setattr(m.httpx, 'get', _Get([_Response('', 404)]))

    info = m.telegram_public_info('ghost')

    assert info['ok'] is False and info['title'] == ''
    assert '404' in info['error'] and info['channel'] == 'ghost'


def test_info_private_page_recognized_without_marker(monkeypatch):
    """200, но ни постов, ни шапки — это заглушка приватного канала, а не пустой публичный."""
    monkeypatch.setattr(m.httpx, 'get', _Get(['<div>tgme page preview</div>']))

    info = m.telegram_public_info('private')

    assert info['ok'] is False and 'приватный' in info['error']


def test_info_network_error_reports_type_only(monkeypatch):
    """Сеть оборвалась — в ошибке тип исключения, адреса с токеном/запросом нет."""
    monkeypatch.setattr(m.httpx, 'get', _Get(error=m.httpx.ConnectTimeout('boom')))

    assert m.telegram_public_info('durov')['error'] == 'ConnectTimeout'


# ————— лента —————

def test_posts_parses_ids_dates_and_text(monkeypatch):
    """Пост: id, дата в UTC с `Z`, перевод строки из `<br>`, сущности раскрыты."""
    monkeypatch.setattr(m.httpx, 'get', _Get([_FEED]))

    feed = m.telegram_public_posts('durov')

    assert [p['post'] for p in feed['posts']] == ['durov/101', 'durov/102']
    assert [p['ts'] for p in feed['posts']] == ['2024-05-01 12:00:00Z',
                                                '2024-05-02 12:30:00Z']
    assert feed['posts'][0]['text'].startswith('Привет\nмир')
    assert feed['ok'] is True and feed['error'] == ''


def test_posts_keeps_visible_link_and_collects_urls(monkeypatch):
    """Ссылка, повторяющая адрес, остаётся адресом; отдельный текст — текстом с адресом."""
    monkeypatch.setattr(m.httpx, 'get', _Get([_FEED]))

    post = m.telegram_public_posts('durov')['posts'][0]

    assert post['links'] == ['https://t.me/durov', 'https://x.io/a']
    assert 't.me/durov' in post['text'] and 'read https://x.io/a' in post['text']


def test_posts_mentions_shorter_than_four_letters_skipped(monkeypatch):
    """Упоминание — `@` и от четырёх знаков: `@ab` в текст поста не упоминает никого."""
    page = ('<div class="tgme_widget_message" data-post="c/1"><time datetime="'
            '2024-05-01T12:00:00+00:00"></time><div class="tgme_widget_message_text">'
            'see @ab and @longname</div></div>')
    monkeypatch.setattr(m.httpx, 'get', _Get([page]))

    assert m.telegram_public_posts('c')['posts'][0]['mentions'] == ['@longname']


def test_posts_walks_pages_and_reports_next(monkeypatch):
    """`pages=2`: вторая страница запрошена по `before` из первой; `next` — курсор листания."""
    got = _Get([_FEED, _POST.format(n=90, ts='2024-04-01T00:00:00+00:00')
                + '<a href="/s/durov?before=90">Next</a>'])
    monkeypatch.setattr(m.httpx, 'get', got)

    feed = m.telegram_public_posts('durov', pages=2)

    assert [c.get('before') for c in got.calls] == [None, 101]
    assert feed['next'] == 90
    assert [p['post'] for p in feed['posts']] == ['durov/101', 'durov/102', 'durov/90']


def test_posts_last_page_without_pager_ends_paging(monkeypatch):
    """Последняя взята, ссылки старше неё на странице нет — листание окончено, `next=None`."""
    got = _Get([_FEED, _POST.format(n=90, ts='2024-04-01T00:00:00+00:00')])
    monkeypatch.setattr(m.httpx, 'get', got)

    feed = m.telegram_public_posts('durov', pages=3)

    assert len(got.calls) == 2 and feed['next'] is None
    assert [p['post'] for p in feed['posts']] == ['durov/101', 'durov/102', 'durov/90']


def test_posts_stops_when_pager_repeats_current_cursor(monkeypatch):
    """`?before=` указывает на уже пройденную страницу — листание обрывается, а не крутится."""
    loop = _POST.format(n=90, ts='2024-04-01T00:00:00+00:00') + '<a href="?before=101">'
    got = _Get([_FEED, loop])
    monkeypatch.setattr(m.httpx, 'get', got)

    feed = m.telegram_public_posts('durov', pages=5)

    assert feed['next'] is None and len(got.calls) == 2


def test_posts_without_posts_carries_the_reason(monkeypatch):
    """Ни одного поста и страница не взялась — `ok=False` и та же причина в `error`."""
    got = _Get([_Response('', 429)])
    monkeypatch.setattr(m.httpx, 'get', got)

    feed = m.telegram_public_posts('durov', pages=2)

    assert feed['ok'] is False and feed['posts'] == [] and '429' in feed['error']


def test_posts_bad_datetime_stays_as_is(monkeypatch):
    """Дата в разметке битая — пост не теряется, `ts` отдаётся как прочитано."""
    page = ('<div class="tgme_widget_message" data-post="c/1"><time datetime="not-a-date">'
            '</time><div class="tgme_widget_message_text">текст</div></div>')
    monkeypatch.setattr(m.httpx, 'get', _Get([page]))

    assert m.telegram_public_posts('c')['posts'][0]['ts'] == 'not-a-date'
