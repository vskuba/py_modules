"""Тесты проверки входа — офлайн: вердикт по адресу и срок cookie, браузера нет."""
from browser_.browser_login_check import (
    _chrome_cookie,
    browser_login_check_cookies,
    browser_login_check_verdict,
)

NOW = 1_000_000.0
DAY = 86400


def test_вердикт_форма_входа_значит_вышел():
    url = 'https://www.linkedin.com/login?session_redirect=x'
    assert browser_login_check_verdict(url, ['/login'], ['/checkpoint']) == 'logged_out'


def test_вердикт_закрытая_страница_значит_жив():
    url = 'https://www.linkedin.com/feed/'
    assert browser_login_check_verdict(url, ['/login'], ['/checkpoint']) == 'alive'


def test_вердикт_проверка_человека_сильнее_формы_входа():
    url = 'https://www.linkedin.com/checkpoint/challenge?next=/login'
    assert browser_login_check_verdict(url, ['/login'], ['/checkpoint']) == 'challenge'


def test_cookie_берутся_только_нужные_и_без_значений():
    cookies = [
        {'name': 'li_at', 'value': 'SECRET', 'expires': NOW + 365 * DAY},
        {'name': 'lidc', 'value': 'x', 'expires': NOW + DAY},
    ]
    rows = browser_login_check_cookies(cookies, ['li_at'], now=NOW)
    assert rows == [{'name': 'li_at', 'session_only': False, 'in_days': 365.0}]
    assert 'SECRET' not in str(rows)


def test_cookie_сессионная_без_срока():
    rows = browser_login_check_cookies(
        [{'name': 'auth_session', 'expires': -1}], ['auth_session'], now=NOW)
    assert rows == [{'name': 'auth_session', 'session_only': True, 'in_days': None}]


def test_cookie_одно_имя_на_двух_доменах_берётся_ранняя():
    cookies = [{'name': 'li_at', 'expires': NOW + 100 * DAY},
               {'name': 'li_at', 'expires': NOW + 5 * DAY}]
    rows = browser_login_check_cookies(cookies, ['li_at'], now=NOW)
    assert [row['in_days'] for row in rows] == [5.0]


def test_cookie_нет_в_профиле_пустой_список():
    assert browser_login_check_cookies([{'name': 'x', 'expires': NOW}], ['li_at'], now=NOW) == []


def test_chrome_время_из_микросекунд_1601_в_секунды_unix():
    # 2027-01-01 00:00:00 UTC в эпохе Chrome
    chrome = (1798761600 + 11644473600) * 1_000_000
    assert _chrome_cookie(('.x.com', 'li_at', chrome, 1)) == {'name': 'li_at', 'expires': 1798761600.0}


def test_chrome_сессионная_cookie_без_срока():
    assert _chrome_cookie(('.x.com', 'auth', 0, 0))['expires'] == -1
    assert _chrome_cookie(('.x.com', 'auth', 123, 0))['expires'] == -1
