"""Тесты `web_wall`: вердикт «стена или ответ» — офлайн, вся логика в разборе.

`web_wall_scan` чистая: проверяются порядок правил (лимит раньше текста,
challenge раньше капчи), пары-условия (телефон — только с словом) и улики.
`web_wall_probe` — сеть подменена.
"""
import asyncio

import web_.web_wall as wall_mod
from web_.web_wall import web_wall_probe, web_wall_scan


# ————— чистый разбор —————

def test_clean_page_is_not_a_wall():
    """Обычная страница — не стена: пустой вердикт, действие none."""
    assert web_wall_scan('<form><input name="email"></form>') == {
        'wall': '', 'action': 'none', 'wait': None, 'evidence': []}


def test_rate_limit_by_status_and_header():
    """429 + Retry-After: ждать столько, сколько сказал сайт, улики по обеим находкам."""
    v = web_wall_scan(' глушка с капчей g-recaptcha ', status=429,
                      headers={'Retry-After': '120'})
    assert v['wall'] == 'limit' and v['action'] == 'wait' and v['wait'] == 120
    assert v['evidence'] == ['status 429', 'Retry-After=120']


def test_rate_limit_words_win_over_captcha_html():
    """Страница-глушка лимита полна слов про капчу — сначала лимит, не капча."""
    v = web_wall_scan('too many requests, g-recaptcha', status='200')
    assert v['wall'] == 'limit' and v['evidence'] == ['rate-limit словами']
    assert v['wait'] is None                          # сайт окно не назначил


def test_cf_challenge_by_header_without_html():
    """Cloudflare умеет прилететь без challenge-страницы — заголовок решает."""
    v = web_wall_scan('', headers={'CF-Mitigated': 'Challenge'})
    assert v['wall'] == 'challenge' and v['action'] == 'human'


def test_kinds_and_their_actions():
    """Каждая стена названа своим маркером; замок антибрутфорса — сменой выхода."""
    assert web_wall_scan('Just a moment...')['wall'] == 'challenge'
    assert web_wall_scan('<div class="g-recaptcha"></div>')['wall'] == 'captcha'
    assert web_wall_scan('верифікація особи: РНОКПП')['wall'] == 'identity'
    assert web_wall_scan('Access denied by company policy')['wall'] == 'blocked'
    lock = web_wall_scan('too many failed attempts')
    assert lock['wall'] == 'lock' and lock['action'] == 'change_exit'


def test_challenge_outranks_captcha_inside_it():
    """Форма тонет внутри challenge-страницы с виджетом: вердикт — challenge."""
    v = web_wall_scan('challenges.cloudflare.com ... <div class="g-recaptcha">')
    assert v['wall'] == 'challenge'


def test_phone_needs_both_field_and_the_ask():
    """Телефон — только пара: `type="tel"` в доставке магазина — не стена."""
    assert web_wall_scan('<input type="tel"> введите код подтверждения')['wall'] == 'phone'
    assert web_wall_scan('<input type="tel"> адрес доставки')['wall'] == ''


def test_blocked_statuses():
    """451 блокирует без слов; 403 — только с текстом блока; 403 'пусто' — не блок."""
    assert web_wall_scan('', status=451)['wall'] == 'blocked'
    assert web_wall_scan('аккаунт заблокирован', status=403)['wall'] == 'blocked'
    assert web_wall_scan('просто доступ закрыт', status=403)['wall'] == ''


def test_status_is_a_string_too():
    """Коды приезжают и строкой — вердикт не должен от этого съезжать."""
    assert web_wall_scan('', status='429')['wall'] == 'limit'
    assert web_wall_scan('too many requests', status='429')['evidence'] == ['status 429']


# ————— качалка (подменённая) —————

def test_probe_adds_status_and_final_url(monkeypatch):
    """`web_wall_probe` — вердикт скана плюс фактические код и адрес ответа."""
    class _Resp:
        status_code, url = 403, 'https://site.test/challenge.html'
        text = 'Just a moment'
        headers = {}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            return _Resp()

    monkeypatch.setattr(wall_mod, 'http_pool_client', lambda **kw: _Client())
    v = asyncio.run(web_wall_probe('https://site.test/'))
    assert v['wall'] == 'challenge' and v['status'] == 403
    assert v['url'] == 'https://site.test/challenge.html'
