"""Тесты auth-примитивов: приём токена из заголовков, хеш пароля, владелец токена — офлайн.

База подставная (у примитива от `db` ожидается только `execute`/`fetchone`), заголовки —
настоящий `starlette.datastructures.Headers` (он регистр заголовка не различает, как HTTP).
bcrypt не подменяем: проверяем настоящее поведение хеша, соли и заглушки.
"""
import asyncio
import re
import string

import bcrypt
import pytest
from starlette.datastructures import Headers

from auth_.auth_primitive import (AUTH_DUMMY_HASH, AUTH_TOKEN_HEADERS, AUTH_TOKEN_PREFIX,
                                  auth_password_hash, auth_token_new, auth_token_of,
                                  auth_token_user)

URL_SAFE = set(string.ascii_letters + string.digits + '-_')


# ————— токен из заголовков —————

def test_bearer_prefix_is_stripped():
    """`Authorization: Bearer <tok>` — в работу идёт токен без префикса."""
    assert auth_token_of(_request(authorization='Bearer tok-abc')) == 'tok-abc'


def test_bearer_prefix_case_insensitive():
    """`Bearer`/`BEARER`/`bearer` — префикс, а не часть токена; сравнение без регистра."""
    for prefix in ('Bearer', 'BEARER', 'bearer', 'BeArEr'):
        assert auth_token_of(_request(authorization=f'{prefix} tok-abc')) == 'tok-abc', prefix


def test_bare_token_in_authorization_is_accepted():
    """Голый токен в `Authorization` принимается: из curl шлют чаще так, чем по спецификации."""
    assert auth_token_of(_request(authorization='raw-token-42')) == 'raw-token-42'


def test_api_key_header_is_accepted():
    """`X-API-KEY` — второй способ; HTTP-регистр имени заголовка не важен."""
    assert auth_token_of(_request(**{'x-api-key': 'key-77'})) == 'key-77'
    assert auth_token_of(_request(**{'X-API-KEY': 'key-77'})) == 'key-77'


def test_authorization_wins_over_api_key():
    """Оба заголовка — берётся первый по `AUTH_TOKEN_HEADERS`, то есть `authorization`."""
    assert AUTH_TOKEN_HEADERS[0] == 'authorization'
    assert auth_token_of(_request(authorization='Bearer tok-a', **{'x-api-key': 'tok-b'})) == 'tok-a'


def test_empty_authorization_falls_through_to_api_key():
    """Пустой (и пробельный) `authorization` — не токен, переходим к `x-api-key`."""
    assert auth_token_of(_request(authorization='', **{'x-api-key': 'tok-b'})) == 'tok-b'
    assert auth_token_of(_request(authorization='   ', **{'x-api-key': 'tok-b'})) == 'tok-b'


def test_no_headers_gives_empty_string():
    """Ни одного заголовка — пустая строка, а не исключение: решает вызывающий."""
    assert auth_token_of(_request()) == ''
    # заголовок есть, но не из списка токенов
    assert auth_token_of(_request(**{'x-some-other': 'noise'})) == ''


def test_spaces_around_prefix_and_token_are_trimmed():
    """Пробелы с краёв заголовка и после `Bearer` не полезны токену — снимаются."""
    assert auth_token_of(_request(authorization='   Bearer   tok-abc   ')) == 'tok-abc'


def test_prefix_constant_matches_documented_one():
    """Префикс именно `bearer ` со пробелом: без него `bearer` из слова токена не режется."""
    assert AUTH_TOKEN_PREFIX == 'bearer '


# ————— генерация токена —————

def test_token_is_url_safe_header():
    """Токен лезет в заголовок — значит только URL-safe символы и приличная длина."""
    token = auth_token_new()
    assert len(token) >= 40
    assert set(token) <= URL_SAFE


def test_tokens_do_not_repeat():
    """32 байта случайности: сто токенов подряд — сто разных."""
    assert len({auth_token_new() for _ in range(100)}) == 100


# ————— хеш пароля —————

@pytest.fixture(scope='module')
def hashed_password():
    """Один настоящий bcrypt-хеш на весь файл: cost по умолчанию дорог (~0.2 с/хеш)."""
    password = 's3cret-pa$$'
    return password, auth_password_hash(password)


def test_password_hash_verifies_with_checkpw(hashed_password):
    """Хеш из примитива — валидный bcrypt: `checkpw` открытого пароля говорит «да»."""
    password, password_hash = hashed_password
    assert bcrypt.checkpw(password.encode(), password_hash.encode())


def test_password_hash_shape_is_bcrypt(hashed_password):
    """В базу кладём строку формата `$2b$<cost>$...`, а не открытый пароль и не md5."""
    _, password_hash = hashed_password
    assert re.fullmatch(r'\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}', password_hash)


def test_password_hash_is_salted():
    """Один пароль дважды — разные хеши: соль на месте, одинаковых строк в базе не видно."""
    password = 'same-password'
    first = auth_password_hash(password)
    second = auth_password_hash(password)
    assert first != second
    assert bcrypt.checkpw(password.encode(), second.encode())


def test_wrong_password_does_not_verify(hashed_password):
    """Опечка на один символ — `checkpw` уже говорит «нет»."""
    _, password_hash = hashed_password
    assert not bcrypt.checkpw(b's3cret-pa33', password_hash.encode())


def test_non_string_password_is_stringified():
    """Не-строка (число из формы) хешируется как её `str` — иначе `.encode()` осыпется."""
    password_hash = auth_password_hash(12345)
    assert bcrypt.checkpw(b'12345', password_hash.encode())
    assert not bcrypt.checkpw(b'123456', password_hash.encode())


def test_dummy_hash_is_real_hash_of_placeholder():
    """Заглушка для несуществующего логина — настоящий bcrypt-хеш `-`: сравнение с ней
    стоит столько же, сколько с живым хешем, и по времени имена логина не перебрать."""
    assert bcrypt.checkpw(b'-', AUTH_DUMMY_HASH.encode())
    assert not bcrypt.checkpw(b'anything-else', AUTH_DUMMY_HASH.encode())


# ————— владелец токена —————

def test_owner_row_returned_and_token_bound_as_parameter():
    """Строка есть — она и возвращается; токен уходит параметром запроса, а не склейкой."""
    db = _FakeDb(row={'id': 7, 'username': 'vasyl'})
    row = asyncio.run(auth_token_user('tok-abc', db, 'SELECT id, username FROM tokens WHERE token=%s'))
    assert row == {'id': 7, 'username': 'vasyl'}
    assert db.calls == [('SELECT id, username FROM tokens WHERE token=%s', ('tok-abc',))]


def test_missing_owner_is_none():
    """Нет строки — `None`, решает вызывающий; пустая строка-словарь — тоже «нет»."""
    assert asyncio.run(auth_token_user('tok', _FakeDb(row=None), 'q')) is None
    assert asyncio.run(auth_token_user('tok', _FakeDb(row={}), 'q')) is None
    assert asyncio.run(auth_token_user('tok', _FakeDb(row=()), 'q')) is None


def test_non_string_token_bound_as_string():
    """Токен приведён к строке до привязки: драйвер видит параметр нужного типа."""
    db = _FakeDb(row={'id': 1})
    asyncio.run(auth_token_user(12345, db, 'q'))
    assert db.calls[0][1] == ('12345',)


# ————— подставные —————


def _request(**headers):
    """Запрос-подделка: только `headers`, и настоящие — `Headers` различает регистр имени."""
    return type('Request', (), {'headers': Headers(headers)})()


class _FakeDb:
    """Минимум примитива от `db`: `execute`/`fetchone` с записью вызовов."""

    def __init__(self, row):
        self.row = row
        self.calls = []

    async def execute(self, query, params=None):
        self.calls.append((query, params))

    async def fetchone(self):
        return self.row
