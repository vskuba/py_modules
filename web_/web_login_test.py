"""Тесты входа формою `web_login`: разбор формы, вердикты входа, обход с ротацией.

httpx кукла целиком: ответы страниц — строки, сетевой пачки нет. Разбираются
решения: чем промах отличается от замка, почему замок — «пара не проверена»,
как пул ротации переживает замылок на другом выходе.
"""
import asyncio

import httpx
import pytest

from web_ import web_login

FORM_HTML = ('<html><body><form action="/login" method="post">'
             '<input name="username" type="text">'
             '<input name="password" type="password">'
             '<select name="zone"><option>1</option></select>'
             '<div class="alert alert-danger">Невірний логін або пароль</div>'
             '</form></body></html>')


class _Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


def _client(monkeypatch, resp=None, raises=None):
    """AsyncClient-кукла на один get/post: отдаёт resp или кидает raises."""
    class C:
        def __init__(self, **kw):
            self.kw = kw

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            if raises:
                raise raises
            return resp

        async def post(self, url, data=None, headers=None):
            if raises:
                raise raises
            return resp
    monkeypatch.setattr(httpx, 'AsyncClient', C)
    return C


# ————— разбор формы —————

def test_form_reads_action_method_and_fail_marker(monkeypatch):
    """Форма: action/method как есть, алерт неудачи — маркер промаха."""
    _client(monkeypatch, _Resp(FORM_HTML, 200))
    res = asyncio.run(web_login.web_login_form('https://s.example/login'))
    assert res['ok'] is True and res['status'] == 200
    assert res['action'] == '/login' and res['method'] == 'POST'
    assert res['fail_marker'] == 'Невірний логін або пароль'


def test_form_defaults_method_post_without_form_refused(monkeypatch):
    """method не указан — POST; страницы без <form> вообще не анкета входа."""
    _client(monkeypatch, _Resp('<form><input name="u"></form>'))
    res = asyncio.run(web_login.web_login_form('https://s.example/x'))
    assert res['method'] == 'POST'
    _client(monkeypatch, _Resp('<html>заглушка</html>', 404))
    res = asyncio.run(web_login.web_login_form('https://s.example/x'))
    assert res['ok'] is False and res['status'] == 404


def test_form_field_names_all_found(monkeypatch):
    """Имена полей найдены все три — по ним зующий подставляет пару."""
    _client(monkeypatch, _Resp(FORM_HTML))
    res = asyncio.run(web_login.web_login_form('https://s.example/login'))
    assert set(res['fields']) == {'username', 'password', 'zone'}


@pytest.mark.xfail(strict=True,
                   reason='BUG: в regex полей группы type предшествует ленивый '
                          '[^>]*? и необязательная группа — она never захватывается: '
                          'любое поле возвращается type="text", пароль и скрытые '
                          'поля неразличимы (fields == {name: "text"} всегда)')
def test_form_reports_password_field_type(monkeypatch):
    """Тип password должен доходить до зующего — по нему заполняют поле."""
    _client(monkeypatch, _Resp(FORM_HTML))
    res = asyncio.run(web_login.web_login_form('https://s.example/login'))
    assert res['fields']['password'] == 'password'


# ————— вердикты входа —————

def _try(monkeypatch, text, status=200, raises=None, **kw):
    _client(monkeypatch, _Resp(text, status), raises)
    return asyncio.run(web_login.web_login_try('https://s.example/login',
                                              'u', 'p', **kw))


def test_lock_marker_outranks_fail_marker(monkeypatch):
    """Страница замка выдаёт тот же алерт, что промах: error_attempts решает первым."""
    page = 'error_attempts: 10 ' + 'Невірний логін або пароль'
    res = _try(monkeypatch, page, fail_marker='Невірний логін або пароль')
    assert res['verdict'] == 'замок' and res['sign'] == web_login.LOGIN_LOCK


def test_fail_or_form_marker_is_miss_not_success(monkeypatch):
    """Любой из маркеров — «снова форма», т.е. промах, а не попадание внутрь."""
    for kw in ({'fail_marker': 'wrong password'}, {'form_marker': 'name="username"'}):
        res = _try(monkeypatch, '<form><input name="username">wrong password', **kw)
        assert res['verdict'] == 'промах' and res['sign'] == 'форма входа'


def test_clean_answer_is_success_signed_by_title(monkeypatch):
    """Ни замка, ни формы — успех; знак — взятый `<title>` целиком (обрывок страницы)."""
    res = _try(monkeypatch, '<html><title>Home | Site</title>panel</html>', 200)
    assert res['verdict'] == 'успех' and res['sign'] == '<title>Home | Site</title>'


def test_transport_break_is_failure_signed_by_exception(monkeypatch):
    """Транспорт лёг (не http-ответ) — вердикт сбой с именем исключения, status 0."""
    res = _try(monkeypatch, '', raises=httpx.ConnectError('refused'))
    assert res == {'verdict': 'сбой', 'status': 0, 'sign': 'ConnectError'}


def test_proxy_travels_as_own_transport(monkeypatch):
    """Прокси — отдельным kw клиенту: общий кэш-транспорт дохнет гонкой."""
    seen = {}

    class C:
        def __init__(self, **kw):
            seen.update(kw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, data=None, headers=None):
            return _Resp('<title>ok</title>')
    monkeypatch.setattr(httpx, 'AsyncClient', C)

    asyncio.run(web_login.web_login_try('https://s.example/l', 'u', 'p',
                                        proxy='http://1.2.3.4:8080'))
    assert seen['proxy'] == 'http://1.2.3.4:8080'

    seen.clear()
    asyncio.run(web_login.web_login_try('https://s.example/l', 'u', 'p'))
    assert 'proxy' not in seen                      # без прокси — текущий выход


# ————— обход пар с ротацией —————

def _sweep(monkeypatch, pairs, script, pool=None, workers=1):
    """Прогон sweep с scripted-вердиктами по логину (список — по заходам)."""
    used = []

    async def fake(url, user, pwd, uf, pf, fail_marker='', form_marker='',
                   lock_marker=web_login.LOGIN_LOCK, proxy='', timeout=15):
        used.append((user, proxy))
        v = script[user]
        return {'verdict': v.pop(0) if isinstance(v, list) else v,
                'status': 200, 'sign': ''}
    monkeypatch.setattr(web_login, 'web_login_try', fake)
    res = asyncio.run(web_login.web_login_sweep(pairs, 'https://s/l', pool or {},
                                                workers=workers))
    return res, used


def test_sweep_stops_at_first_hit(monkeypatch):
    """Первое попадание оканчивает обход: дальше пары не дёргаются."""
    res, used = _sweep(monkeypatch, [('a', '1'), ('b', '2'), ('c', '3')],
                       {'a': 'промах', 'b': 'успех', 'c': 'промах'})
    assert res['verdict'] == 'успех' and res['hit'] == ('b', '2')
    assert res['tested'] == 2 and res['skipped'] == 0


def test_sweep_all_misses_counts_every_pair(monkeypatch):
    """Сплошные промахи — 'мимо', каждая пара засчитана, прокси без пула пустой."""
    res, used = _sweep(monkeypatch, [('a', '1'), ('b', '2')],
                       {'a': 'промах', 'b': 'промах'})
    assert res['verdict'] == 'мимо' and res['tested'] == 2
    assert [p for _, p in used] == ['', '']


def test_sweep_lock_burns_proxy_and_retries_same_pair(monkeypatch):
    """Замок — пара НЕ проверена: с burned-выхода пробуем тот же логин заново."""
    ports = iter(['http://p1', 'http://p2'])
    burned = []
    pool = {'next': lambda: next(ports, ''), 'burn': burned.append}
    res, used = _sweep(monkeypatch, [('a', '1')], {'a': ['замок', 'промах']}, pool=pool)
    assert res == {'verdict': 'мимо', 'hit': None, 'tested': 1, 'skipped': 0}
    assert burned == ['http://p1'] and [p for _, p in used] == ['http://p1', 'http://p2']


def test_sweep_lock_without_pool_skips_pair(monkeypatch):
    """Замка без пула повторить нечем: пара в skipped, в tested не попадает."""
    res, used = _sweep(monkeypatch, [('a', '1')], {'a': 'замок'})
    assert res['verdict'] == 'мимо' and res['tested'] == 0 and res['skipped'] == 1


def test_sweep_exhausted_pool_stops_with_исчерпан(monkeypatch):
    """Пула не осталось — вердикт 'исчерпан', непроверенные пары в skipped."""
    ports = iter(['http://p1'])
    pool = {'next': lambda: next(ports, ''), 'burn': lambda p: None}
    res, used = _sweep(monkeypatch, [('a', '1'), ('b', '2')], {'a': 'сбой'}, pool=pool)
    assert res['verdict'] == 'исчерпан' and res['tested'] == 0 and res['skipped'] == 1
