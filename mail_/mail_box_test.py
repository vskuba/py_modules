"""Тесты `mail_box`: диалог с mail.tm и разбор тела письма — офлайн, клиент подставной.

Сеть заменена `httpx.AsyncClient`-подделкой: проверяются порядок вызовов (сначала
аккаунт, потом токен), разбор `hydra:member`/`member`, заголовок Bearer, формы
ошибок и чистая логика `mail_box_links` — без единого пакета наружу.
"""
import asyncio
import re
from types import SimpleNamespace

import httpx
import pytest

import mail_.mail_box as mail_box
from mail_.mail_box import mail_box_links, mail_box_letters, mail_box_new


# ————— завести ящик —————

def test_new_returns_login_password_and_token(monkeypatch):
    """Штатный круг: domains → accounts → token; логин и пароль — своей формы."""
    fake, log = _client(_new_routes())
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got['ok'] is True and got['error'] == '' and got['token'] == 'T-1'
    assert re.fullmatch(r'agent-[0-9a-f]{6}@bx\.test', got['login']), got['login']
    assert re.fullmatch(r'Xq7![0-9a-f]{12}', got['password']), got['password']
    assert [u.split(mail_box.API)[-1] for _, u, _ in log] == ['/domains', '/accounts', '/token']


def test_new_token_exchange_carries_created_credentials(monkeypatch):
    """Токен выменивается на ровно тот адрес и пароль, что сами создали."""
    fake, log = _client(_new_routes())
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    creds = {'address': got['login'], 'password': got['password']}
    assert log[1][2]['json'] == creds           # создали аккаунт
    assert log[2][2]['json'] == creds           # тем же обменяли токен


def test_new_understands_old_member_key(monkeypatch):
    """Старый mail.tm кладёт домены в `member`, а не `hydra:member` — адрес строится и там."""
    fake, _ = _client(_new_routes({'member': [{'domain': 'old.test'}]}))
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got['ok'] is True and got['login'].endswith('@old.test')


def test_new_account_rejected_names_status_and_skips_token(monkeypatch):
    """Аккаунт не создан — токен не выманивается, а код отказа назван словами."""
    routes = {'/domains': _Resp({'hydra:member': [{'domain': 'bx.test'}]}),
              '/accounts': _Resp(status=422)}
    fake, log = _client(routes)
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got['ok'] is False and got['error'] == 'account 422'
    assert got['login'] == '' and got['token'] == ''
    assert len(log) == 2                        # вызова /token не было


def test_new_token_rejected_keeps_credentials_but_not_token(monkeypatch):
    """Почта-сервис дал отказ на обмен — адрес и пароль отдаём, токен пустой."""
    routes = _new_routes()
    routes['/token'] = _Resp({'detail': 'nope'}, status=401)
    fake, _ = _client(routes)
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got['ok'] is False and got['token'] == ''
    assert got['login'].endswith('@bx.test') and got['password'].startswith('Xq7!')
    assert got['error'] == 'почта-сервис вернул не токен'


def test_new_token_answer_without_token_field_is_named(monkeypatch):
    """200 без поля `token` — это названная ошибка, а не KeyError наружу."""
    routes = _new_routes()
    routes['/token'] = _Resp({}, status=200)
    fake, _ = _client(routes)
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got['ok'] is False and got['error'] == 'KeyError'


def test_new_network_failure_is_named_not_raised(monkeypatch):
    """Сеть легла — наружу словарь с именем беды, а не исключение."""
    fake, _ = _client({}, boom=httpx.ConnectError('no route'))
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_new())

    assert got == {'ok': False, 'login': '', 'password': '', 'token': '',
                   'error': 'ConnectError'}


# ————— прочитать письма —————

def test_letters_parse_fields_links_and_new_ids(monkeypatch):
    """Письмо списка: id, отправитель, тема, ссылки из introText; `new` — свежие id."""
    payload = {'hydra:member': [{'id': '7', 'from': {'address': 'hi@site.test'},
                                 'subject': 'Confirm',
                                 'introText': 'go https://site.test/a?k=1 now'}]}
    fake, log = _client({'/messages': _Resp(payload)})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters({'login': 'a@bx.test', 'token': 'T-1'}))

    assert got['ok'] is True and got['new'] == ['7'] and got['error'] == ''
    [letter] = got['letters']
    assert letter['id'] == '7' and letter['from'] == 'hi@site.test'
    assert letter['subject'] == 'Confirm'
    assert letter['links'] == ['https://site.test/a?k=1']


def test_letters_send_box_token_as_bearer(monkeypatch):
    """Ящик опознаётся заголовком `Authorization: Bearer <token>`."""
    fake, log = _client({'/messages': _Resp({'hydra:member': []})})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    asyncio.run(mail_box_letters({'login': 'a@bx.test', 'token': 'T-1'}))

    assert log[0][2]['headers'] == {'Authorization': 'Bearer T-1'}


def test_letters_seen_ids_are_excluded(monkeypatch):
    """`seen` — чтобы следующий заход не повторял прошлые письма."""
    payload = {'hydra:member': [_msg('7'), _msg('8')]}
    fake, _ = _client({'/messages': _Resp(payload)})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box(), seen=['7']))

    assert [l['id'] for l in got['letters']] == ['8'] and got['new'] == ['8']


def test_letters_intro_capped_at_120_chars(monkeypatch):
    """Приветствие в выдачу едет обрезанным — простыню на 300 знаков не тащим."""
    payload = {'hydra:member': [{'id': '1', 'introText': 'word ' * 60}]}
    fake, _ = _client({'/messages': _Resp(payload)})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box()))

    assert len(got['letters'][0]['intro']) == 120


def test_letters_understands_old_member_key(monkeypatch):
    """Тот же fallback на старый `member` и в списке писем."""
    fake, _ = _client({'/messages': _Resp({'member': [_msg('3')]})})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box()))

    assert [l['id'] for l in got['letters']] == ['3']


def test_letters_answer_without_list_is_usable_empty(monkeypatch):
    """Ответ вообще без списка писем — пустая выдача, а не авария."""
    fake, _ = _client({'/messages': _Resp({'detail': 'page not found'})})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box()))

    assert got['ok'] is True and got['letters'] == [] and got['new'] == []


def test_letters_without_sender_come_with_empty_from(monkeypatch):
    """У письма без `from` отправитель — пустая строка, а не крах разбора."""
    fake, _ = _client({'/messages': _Resp({'hydra:member': [{'id': '5'}]})})
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box()))

    assert got['letters'][0]['from'] == '' and got['letters'][0]['links'] == []


def test_letters_failure_is_named_in_error(monkeypatch):
    """Сеть/разбор осипли — `ok=False` с именем беды, письма пустые."""
    fake, _ = _client({}, boom=httpx.ConnectError('down'))
    monkeypatch.setattr(mail_box, 'httpx', SimpleNamespace(AsyncClient=fake))
    got = asyncio.run(mail_box_letters(_box()))

    assert got['ok'] is False and got['letters'] == [] and got['new'] == []
    assert got['error'] == 'ConnectError'


# ————— ссылки и токены из тела —————

def test_links_take_urls_in_order_of_appearance():
    """http и https достаются в исходном порядке, целиком, с запросом."""
    text = 'a http://one.test/x then https://two.test/y?k=1'
    assert mail_box_links(text) == ['http://one.test/x', 'https://two.test/y?k=1']


def test_links_add_long_token_without_url():
    """Токен без адреса (20+ знаков алфавита) — тоже находка: им пользуются без ссылки."""
    token = 'Ab3' * 7                            # 21 знак
    assert mail_box_links(f'код {token} введи вручную') == [token]


def test_links_ignore_short_words_and_plain_text():
    """Обычный текст и 19-значный хвост в выдачу не лезут."""
    assert mail_box_links('just a text, nothing secret 1234567890123456789') == []


def test_links_deduplicate_keeping_first_order():
    """Повтор той же ссылки не дублируется, порядок первого появления живёт."""
    text = 'https://a.test/x again https://a.test/x and more'
    assert mail_box_links(text) == ['https://a.test/x']


def test_links_empty_text_gives_nothing():
    assert mail_box_links('') == []


@pytest.mark.xfail(strict=True, reason='BUG: mail_box_links берёт из HTML-анкера '
                                       'ссылку с хвостом разметки — `\\S+` не знает про кавычку, '
                                       'и mail_wait_follow пошёл бы по битому адресу')
def test_bug_url_inside_html_anchor_must_be_clean():
    """Ссылка из `<a href="…">` обязана выходить чистой — тело письма часто HTML."""
    links = mail_box_links('<a href="https://site.test/confirm?k=abc">Go</a>')
    assert links == ['https://site.test/confirm?k=abc']


# ————— подставные —————

class _Resp:
    """Ответ подделки: нужный статус и отдаваемый json."""

    def __init__(self, payload=None, status=200):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


def _client(routes, boom=None):
    """Замена `httpx.AsyncClient`: отвечает по хвосту адреса, пишет log вызовов (метод, url, kw)."""
    log = []

    class _Fake:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kw):
            log.append(('GET', url, kw))
            if boom:
                raise boom
            return _route(url, routes)

        async def post(self, url, **kw):
            log.append(('POST', url, kw))
            if boom:
                raise boom
            return _route(url, routes)
    return _Fake, log


def _route(url, routes):
    """Ответ по хвосту адреса; чужой адрес — громкая ошибка теста, а не тихая подмена."""
    for frag, resp in routes.items():
        if url.endswith(frag):
            return resp
    raise AssertionError(f'неожиданный адрес {url}')


def _new_routes(domains_payload=None):
    """Штатный ответ mail.tm на круг domains → accounts → token."""
    return {'/domains': _Resp(domains_payload or {'hydra:member': [{'domain': 'bx.test'}]}),
            '/accounts': _Resp(status=201),
            '/token': _Resp({'token': 'T-1'}, status=200)}


def _msg(id, frm='hi@site.test', subject='Hi', intro=''):
    return {'id': id, 'from': {'address': frm}, 'subject': subject, 'introText': intro}


def _box():
    return {'login': 'agent-aa@bx.test', 'token': 'T-1'}
