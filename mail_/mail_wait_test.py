"""Тесты `mail_wait`: ожидание письма и проведение ссылки — офлайн: почта и HTTP подставлены.

`mail_box_letters` и `_wait_raw` заменены скриптом по страницам опросов, `http_pool_client` —
клиентом-подделкой; вердикты `mail_wait_follow` считаются настоящим `web_wall_scan` по
подставному телу ответа. Ссылок наружу ни на одном тесте.
"""
import asyncio

import mail_.mail_wait as mail_wait
from mail_.mail_wait import mail_wait_follow, mail_wait_letter
from web_.web_wall import WEB_WALL_UA

BOX = {'login': 'agent-aa@bx.test', 'token': 'T-1'}


# ————— дождаться письма —————

def test_letter_merges_links_from_intro_and_full_body(monkeypatch):
    """Ссылки introText и полного тела склеиваются без дублей; тело читается по id письма."""
    page = _page(_msg('1', links=['https://a.test/1']))
    raw = _raw('body says https://b.test/2 and again https://a.test/1', '')
    monkeypatch.setattr(mail_wait, 'mail_box_letters', _polls(page))
    monkeypatch.setattr(mail_wait, '_wait_raw', raw)
    got = asyncio.run(mail_wait_letter(BOX, timeout=5, every=0))

    assert got['ok'] is True and got['found'] is True and got['id'] == '1'
    assert got['links'] == ['https://a.test/1', 'https://b.test/2']
    assert got['seen'] == ['1'] and got['error'] == ''
    assert raw.got == ['1']


def test_letter_keeps_polling_until_letter_arrives(monkeypatch):
    """Пустые заходы — не беда: опрос повторяется, пока письмо не придёт."""
    polls = _polls(_page(), _page(), _page(_msg('2')))
    monkeypatch.setattr(mail_wait, 'mail_box_letters', polls)
    monkeypatch.setattr(mail_wait, '_wait_raw', _raw(''))
    got = asyncio.run(mail_wait_letter(BOX, timeout=5, every=0))

    assert got['found'] is True and got['id'] == '2'
    assert len(polls.calls) == 3                # два пустых захода, третий с письмом


def test_letter_contains_skips_foreign_but_marks_it_seen(monkeypatch):
    """Чужое письмо — мимо и в `seen`, чтобы следующий круг его не пережёвывал."""
    foreign = _msg('1', frm='ads@other.test', subject='Sale')
    right = _msg('2', frm='no-reply@site.test')
    monkeypatch.setattr(mail_wait, 'mail_box_letters', _polls(_page(foreign), _page(right)))
    raw = _raw('go https://site.test/ok')
    monkeypatch.setattr(mail_wait, '_wait_raw', raw)
    got = asyncio.run(mail_wait_letter(BOX, contains='site.test', timeout=5, every=0))

    assert got['found'] is True and got['id'] == '2'
    assert got['seen'] == ['1', '2']
    assert raw.got == ['2']                     # чужое тело не читалось


def test_letter_contains_matches_case_insensitively(monkeypatch):
    """Домен площадки в `contains` любого регистра — письмо наше."""
    monkeypatch.setattr(mail_wait, 'mail_box_letters', _polls(_page(_msg('1'))))
    monkeypatch.setattr(mail_wait, '_wait_raw', _raw(''))
    got = asyncio.run(mail_wait_letter(BOX, contains='SITE.TEST', timeout=5, every=0))

    assert got['found'] is True and got['id'] == '1'


def test_letter_seed_seen_comes_back_sorted(monkeypatch):
    """Вчерашние id из `seen` возвращаются в выдаче — следующий заход продолжает список."""
    monkeypatch.setattr(mail_wait, 'mail_box_letters', _polls(_page(_msg('1'))))
    monkeypatch.setattr(mail_wait, '_wait_raw', _raw(''))
    got = asyncio.run(mail_wait_letter(BOX, seen=['9', '7'], timeout=5, every=0))

    assert got['found'] is True and got['seen'] == ['1', '7', '9']


def test_letter_api_failure_carries_error_and_seen(monkeypatch):
    """Ящик не ответил — ждём названную беду и сохранённый список прочитанного, без ожидания."""
    polls = _polls({'ok': False, 'letters': [], 'new': [], 'error': 'ConnectError'})
    monkeypatch.setattr(mail_wait, 'mail_box_letters', polls)
    got = asyncio.run(mail_wait_letter(BOX, seen=['9', '7'], timeout=5, every=0))

    assert got['ok'] is False and got['found'] is False
    assert got['error'] == 'ConnectError' and got['links'] == []
    assert got['seen'] == ['7', '9']
    assert len(polls.calls) == 1                # на мёртвом ящике не долбит


def test_letter_timeout_admits_no_letter_in_window(monkeypatch):
    """Окно вышло при пустом ящике — ok=True, found=False, окно названо в ошибке."""
    monkeypatch.setattr(mail_wait, 'mail_box_letters',
                        _polls(repeat={'ok': True, 'letters': [], 'new': [], 'error': ''}))
    got = asyncio.run(mail_wait_letter(BOX, timeout=0.05, every=0))

    assert got['ok'] is True and got['found'] is False and got['id'] == ''
    assert 'письма нет' in got['error'] and '0 с' in got['error']


# ————— провести ссылку —————

def test_follow_plain_page_counts_done(monkeypatch):
    """200 без стен и кнопок — подтверждение пройдено, вердикт `done`."""
    log = []
    monkeypatch.setattr(mail_wait, 'http_pool_client', _pool(_Resp('Thank you, your address is active.'), log))
    got = asyncio.run(mail_wait_follow('https://site.test/confirm/123'))

    assert got['ok'] is True and got['verdict'] == 'done' and got['error'] == ''
    assert got['status'] == 200 and got['url'] == 'https://site.test/final'
    assert got['wall']['wall'] == ''


def test_follow_goes_out_through_given_proxy_with_browser_ua(monkeypatch):
    """Токены привязывают к IP: выход регистрации обязан дойти до транспорта, редиректы — живые."""
    log = []
    monkeypatch.setattr(mail_wait, 'http_pool_client', _pool(_Resp('ok'), log))
    asyncio.run(mail_wait_follow('https://site.test/x', proxy='http://exit:8080'))

    assert log[0]['proxy'] == 'http://exit:8080'
    assert log[0]['follow_redirects'] is True
    assert log[0]['headers'] == {'User-Agent': WEB_WALL_UA}


def test_follow_denied_names_status_and_asks_reissue(monkeypatch):
    """4xx по ссылке — вердикт `denied` с кодом: это сожжённая ссылка, нужен перевыпуск."""
    monkeypatch.setattr(mail_wait, 'http_pool_client',
                        _pool(_Resp('This confirmation link was already used.', status=410), []))
    got = asyncio.run(mail_wait_follow('https://site.test/confirm/old'))

    assert got['ok'] is False and got['verdict'] == 'denied'
    assert 'status 410' in got['error']


def test_follow_wall_beats_status_code(monkeypatch):
    """Стена на 403 — вердикт `wall`, а не `denied`: долбить бессмысленно, нужен человек."""
    monkeypatch.setattr(mail_wait, 'http_pool_client',
                        _pool(_Resp('Sorry. Just a moment...', status=403), []))
    got = asyncio.run(mail_wait_follow('https://site.test/confirm/1'))

    assert got['ok'] is False and got['verdict'] == 'wall'
    assert got['wall']['wall'] == 'challenge' and 'стена' in got['error']


def test_follow_rate_limit_is_wall_not_denied(monkeypatch):
    """429 — окно лимита, а не отказ ссылки: вердикт `wall`, повтор позже, ссылку не жечь."""
    monkeypatch.setattr(mail_wait, 'http_pool_client',
                        _pool(_Resp('Too Many Requests', status=429), []))
    got = asyncio.run(mail_wait_follow('https://site.test/confirm/2'))

    assert got['verdict'] == 'wall' and got['wall']['wall'] == 'limit'


def test_follow_button_page_wants_real_click(monkeypatch):
    """Кнопка «Confirm» на странице — ссылкой не взять, вердикт `button`."""
    monkeypatch.setattr(mail_wait, 'http_pool_client',
                        _pool(_Resp('<form><button type="submit">Confirm your email</button></form>'), []))
    got = asyncio.run(mail_wait_follow('https://site.test/confirm/3'))

    assert got['ok'] is False and got['verdict'] == 'button'
    assert got['status'] == 200 and 'клика' in got['error']


def test_follow_button_without_ask_word_is_done(monkeypatch):
    """Кнопка без слова подтверждения — обычная страница, а не защита от сканеров."""
    monkeypatch.setattr(mail_wait, 'http_pool_client',
                        _pool(_Resp('<button>Continue to site</button>'), []))
    got = asyncio.run(mail_wait_follow('https://site.test/after'))

    assert got['ok'] is True and got['verdict'] == 'done'


# ————— подставные —————

class _Resp:
    """Ответ клиента-подделки: тело, статус, финальный адрес, заголовки."""

    def __init__(self, text='', status=200, url='https://site.test/final', headers=None):
        self.text, self.status_code, self.url = text, status, url
        self.headers = headers or {}


def _pool(resp, log):
    """Замена `http_pool_client`: помнит сборку клиента, отдаёт один и тот же ответ."""
    def factory(*, timeout=10, proxy='', **kw):
        log.append({'timeout': timeout, 'proxy': proxy, **kw})

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, **kw):
                return resp
        return _Client()
    return factory


def _polls(*pages, repeat=None):
    """Замена `mail_box_letters`: страницы опросов по очереди, `repeat` — после конца списка."""
    seq, calls = list(pages), []

    async def fake(box, seen=()):
        calls.append(sorted(seen))
        return seq.pop(0) if seq else repeat
    fake.calls = calls
    return fake


def _raw(*parts):
    """Замена `_wait_raw`: помнит, какие id читались, отдаёт части тела."""
    got = []

    async def fake(box, msg_id):
        got.append(msg_id)
        return list(parts)
    fake.got = got
    return fake


def _page(*letters):
    return {'ok': True, 'letters': list(letters), 'new': [l['id'] for l in letters],
            'error': ''}


def _msg(id, frm='hi@site.test', subject='Confirm', links=None):
    return {'id': id, 'from': frm, 'subject': subject, 'intro': '',
            'links': links or [f'https://{frm.split("@")[-1]}/one']}
