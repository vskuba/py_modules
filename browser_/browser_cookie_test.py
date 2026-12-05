"""Тесты отбора cookie: правила домена/пути/secure, Netscape, срок входа, файлы — офлайн.

Никакого браузера: состояние — обычный словарь, каталог — `tmp_path`. Проверяется
браузерная семантика отбора (каждое условие в `browser_cookie_header` отвечает за
реальный случай) и то, что имя файла из запроса не уводит запись в чужой каталог.
"""
import json
import os
import time

import pytest

import browser_.browser_cookie as ck


def _cookie(name, domain='example.com', path='/', value='1', expires=-1, secure=False):
    return {'name': name, 'domain': domain, 'path': path, 'value': value,
            'expires': expires, 'secure': secure}


FUTURE = 2 ** 31 - 1


# ————— строка Cookie: —————

def test_header_empty_state_is_empty_string():
    assert ck.browser_cookie_header({}, 'https://example.com') == ''


def test_header_subdomain_dot_and_exact_host():
    """Точка в начале домена — «и поддомены»; без точки — ровно этот хост."""
    state = {'cookies': [_cookie('wide', domain='.example.com'),
                         _cookie('strict', domain='api.example.com')]}

    assert ck.browser_cookie_header(state, 'https://api.example.com/x') == 'wide=1; strict=1'
    assert ck.browser_cookie_header(state, 'https://example.com/x') == 'wide=1'
    assert ck.browser_cookie_header(state, 'https://evil.com/x') == ''


def test_header_host_case_does_not_matter():
    state = {'cookies': [_cookie('sid', domain='.Example.COM')]}

    assert ck.browser_cookie_header(state, 'https://API.Example.com/x') == 'sid=1'


def test_header_respects_path_scope():
    state = {'cookies': [_cookie('admin', path='/admin'),
                         _cookie('root', path='/')]}

    assert ck.browser_cookie_header(state, 'https://example.com/admin/users') == 'admin=1; root=1'
    assert ck.browser_cookie_header(state, 'https://example.com/login') == 'root=1'


def test_header_secure_only_never_travels_over_http():
    """Отданный открытым текстом session cookie — украденный session cookie."""
    state = {'cookies': [_cookie('sid', secure=True)]}

    assert ck.browser_cookie_header(state, 'https://example.com') == 'sid=1'
    assert ck.browser_cookie_header(state, 'http://example.com') == ''


def test_header_expired_dropped_session_kept():
    state = {'cookies': [_cookie('протух', expires=time.time() - 1),
                         _cookie('вечная', expires=0),
                         _cookie('сессионная', expires=-1)]}

    assert ck.browser_cookie_header(state, 'https://example.com') == 'вечная=1; сессионная=1'


def test_header_malformed_entries_are_ignored():
    state = {'cookies': ['не словарь', {'value': '1'}, {'name': 'ok'}]}
    state['cookies'].append({'name': 'ok2', 'domain': 'example.com', 'value': 'v'})

    assert ck.browser_cookie_header(state, 'https://example.com') == 'ok2=v'


def test_cookies_from_junk_is_empty():
    assert ck._cookies({'cookies': 'не список'}) == []
    assert ck._cookies({}) == []


# ————— Netscape —————

def test_netscape_has_header_and_session_zeroes():
    state = {'cookies': [_cookie('sid', domain='.example.com'),
                         _cookie('host_only', domain='example.com')]}

    lines = ck.browser_cookie_netscape(state).splitlines()

    assert lines[0] == '# Netscape HTTP Cookie File'
    assert lines[1].startswith('#')
    fields = lines[2].split('\t')
    assert fields[0] == '.example.com' and fields[1] == 'TRUE' and fields[4] == '0'
    assert lines[3].split('\t')[1] == 'FALSE', 'домен без точки — не поддомены'


def test_netscape_skips_domainless():
    """Cookie без домена в файл не едет: её некуда применять."""
    answer = ck.browser_cookie_netscape({'cookies': [{'name': 'x', 'value': '1'}]})

    assert len(answer.splitlines()) == 2 and answer.endswith('\n')


# ————— когда вход умрёт —————

def test_expiry_earliest_dated_cookie_wins():
    now = time.time()
    state = {'cookies': [_cookie('a', expires=now + 7 * 86400),
                         _cookie('b', expires=now + 3 * 86400)]}

    answer = ck.browser_cookie_expiry(state)

    assert answer['total'] == 2
    assert 3 * 86400 - 2 < answer['in_sec'] < 3 * 86400 + 2
    assert answer['expires_at'] and answer['in_days'] == 3.0
    assert answer['soon'] is False


def test_expiry_soon_within_a_day():
    state = {'cookies': [_cookie('a', expires=time.time() + 3 * 3600)]}

    assert ck.browser_cookie_expiry(state)['soon'] is True


def test_expiry_expired_and_session_only_are_counted_apart():
    state = {'cookies': [_cookie('мертвая', expires=time.time() - 5),
                         _cookie('сессионная', expires=-1)]}

    answer = ck.browser_cookie_expiry(state)

    assert answer['expired'] == 1 and answer['session_only'] == 1
    assert answer['total'] == 2 and answer['expires_at'] == '' and answer['soon'] is False


def test_expiry_broken_state_is_zeroed():
    for junk in (None, {}, {'cookies': 'не список'}):
        answer = ck.browser_cookie_expiry(junk)

        assert answer == {'expires_at': '', 'in_sec': 0, 'in_days': 0, 'soon': False,
                          'session_only': 0, 'expired': 0, 'total': 0}


# ————— файлы состояния: имя, запись, чтение —————

@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, 'BROWSER_COOKIE_DIR', str(tmp_path))
    return tmp_path


def test_state_roundtrip_keeps_file_secret(state_dir):
    path = ck.browser_cookie_state_save({'cookies': [_cookie('sid')]}, 'проба')

    assert path == str(state_dir / 'проба.json')
    assert oct(os.stat(path).st_mode)[-3:] == '600', 'файл входа равен паролю'
    assert ck.browser_cookie_state_load('проба')['cookies'][0]['name'] == 'sid'
    assert not list(state_dir.glob('*.json.tmp'))


def test_state_name_is_cleaned_from_paths():
    """Каталоги отбрасываются целиком, пробелы становятся `_`, юникод остаётся именем."""
    assert os.path.basename(ck._path('../../etc/passwd')) == 'passwd.json'
    assert os.path.basename(ck._path('  my state v2  ')) == 'my_state_v2.json'
    assert ck._path('отчёт').endswith('отчёт.json'), 'юникод — имя, а не подчёркивания'


def test_state_name_that_is_all_separators_is_rejected():
    for bad in ('...', '___', '', '  '):
        with pytest.raises(ValueError):
            ck._path(bad)


def test_state_name_limit():
    assert len(os.path.basename(ck._path('a' * 200))) == ck.BROWSER_COOKIE_NAME_LIMIT + 5


def test_state_load_missing_is_empty_not_error(state_dir):
    assert ck.browser_cookie_state_load('несуществует') == {}


@pytest.mark.parametrize('body', ['не json{{{', '[1, 2]'])
def test_state_load_broken_file_is_empty(state_dir, body):
    (state_dir / 'битый.json').write_text(body, encoding='utf-8')

    assert ck.browser_cookie_state_load('битый') == {}


def test_state_overwrite_is_atomic(state_dir):
    ck.browser_cookie_state_save({'v': 1}, 'двойник')
    ck.browser_cookie_state_save({'v': 2}, 'двойник')

    assert json.loads((state_dir / 'двойник.json').read_text(encoding='utf-8')) == {'v': 2}


def test_state_list_sorted_and_only_json(state_dir):
    (state_dir / 'яблочное.json').write_text('{}', encoding='utf-8')
    (state_dir / 'арбузное.json').write_text('{}', encoding='utf-8')
    (state_dir / 'случайный.txt').write_text('не состояние', encoding='utf-8')

    states = ck.browser_cookie_state_list()

    assert [s['name'] for s in states] == ['арбузное', 'яблочное']
    assert states[0]['bytes'] == 2
    assert len(states[0]['saved_at']) == len('2024-01-01 12:00:00')


# ————— доменное правило —————

@pytest.mark.parametrize('host, domain, expected', [
    ('example.com', '.example.com', True),
    ('api.example.com', '.example.com', True),
    ('evil.com', '.example.com', False),
    ('notexample.com', '.example.com', False),   # окончание строки — не граница поддомена
    ('example.com', 'example.com', True),
    ('api.example.com', 'example.com', False),
    ('example.com', 'EXAMPLE.com', True),
    ('example.com', ' .example.com ', True),
    ('', 'example.com', False),
    ('example.com', '', False),
])
def test_domain_match(host, domain, expected):
    assert ck._domain_match(host, domain) is expected


def test_domain_match_never_grows_scope():
    """Без точки в домене — ровно один хост: ширить правило самим нельзя."""
    assert ck._domain_match('sub.example.com', 'example.com') is False
    assert ck._domain_match('example.com.evil.com', '.example.com') is False
