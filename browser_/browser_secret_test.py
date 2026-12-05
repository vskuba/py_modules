"""Тесты шифрования секретных значений — офлайн, на настоящем Fernet.

Ключ всегда подставляется в окружение явно (или убирается), поэтому реальный
`.env` разработчика в тесты не заглядывает и ничего, кроме памяти, не трогает.
"""
import base64

import pytest

import browser_.browser_secret as secret
from browser_.browser_secret import (
    BROWSER_SECRET_ENV_KEY,
    BROWSER_SECRET_PREFIX,
    BROWSER_SECRET_UNREADABLE,
    browser_secret_decrypt,
    browser_secret_encrypt,
    browser_secret_is_encrypted,
    browser_secret_ready,
)


def _key(seed: int) -> str:
    """Рабочий ключ Fernet — 32 байта в base64, как требует формат."""
    return base64.urlsafe_b64encode(bytes((seed * 7 + i) % 256 for i in range(32))).decode()


@pytest.fixture
def key1(monkeypatch):
    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(1))


def test_roundtrip_returns_the_same_value(key1):
    packed = browser_secret_encrypt('hunter2')

    assert packed.startswith(BROWSER_SECRET_PREFIX)
    assert browser_secret_decrypt(packed) == 'hunter2'


def test_roundtrip_of_unicode_and_empty(key1):
    assert browser_secret_decrypt(browser_secret_encrypt('пароль € #test')) == 'пароль € #test'
    assert browser_secret_decrypt(browser_secret_encrypt('')) == ''


def test_ciphertext_hides_the_value(key1):
    packed = browser_secret_encrypt('hunter2')

    assert 'hunter2' not in packed
    assert 'hunter2' not in packed[len(BROWSER_SECRET_PREFIX):]


def test_same_value_packs_differently_but_reads_alike(key1):
    first = browser_secret_encrypt('hunter2')
    second = browser_secret_encrypt('hunter2')

    assert first != second
    assert browser_secret_decrypt(first) == browser_secret_decrypt(second) == 'hunter2'


def test_encrypt_does_not_stack_layers(key1):
    packed = browser_secret_encrypt('hunter2')

    assert browser_secret_encrypt(packed) == packed
    assert browser_secret_decrypt(packed) == 'hunter2'


def test_is_encrypted_goes_by_marker_only():
    assert browser_secret_is_encrypted(BROWSER_SECRET_PREFIX + 'aaaa') is True
    assert browser_secret_is_encrypted('YWJjZGVmZ2hpamts') is False
    assert browser_secret_is_encrypted('https://site.test') is False
    assert browser_secret_is_encrypted('') is False
    assert browser_secret_is_encrypted(None) is False


def test_plain_value_comes_back_untouched(key1):
    # Так в одной колонке живут значения, заведённые до шифрования.
    assert browser_secret_decrypt('https://site.test') == 'https://site.test'
    assert browser_secret_decrypt('') == ''
    assert browser_secret_decrypt(None) == ''


def test_encrypt_without_key_refuses_loudly(monkeypatch):
    monkeypatch.delenv(BROWSER_SECRET_ENV_KEY, raising=False)

    assert browser_secret_ready() is False
    with pytest.raises(RuntimeError) as caught:
        browser_secret_encrypt('hunter2')

    assert BROWSER_SECRET_ENV_KEY in str(caught.value)


def test_decrypt_without_key_says_unreadable(key1, monkeypatch):
    packed = browser_secret_encrypt('hunter2')
    monkeypatch.delenv(BROWSER_SECRET_ENV_KEY, raising=False)

    assert browser_secret_decrypt(packed) == BROWSER_SECRET_UNREADABLE
    assert browser_secret_decrypt('https://site.test') == 'https://site.test'


def test_decrypt_with_foreign_key_says_unreadable(key1, monkeypatch):
    packed = browser_secret_encrypt('hunter2')
    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(2))

    assert browser_secret_decrypt(packed) == BROWSER_SECRET_UNREADABLE


def test_decrypt_of_tampered_text_says_unreadable(key1):
    # Подпись в Fernet не даёт молча выдать мусор из изменённой строки.
    packed = browser_secret_encrypt('hunter2')
    body = packed[len(BROWSER_SECRET_PREFIX):]
    middle = len(body) // 2
    letter = 'B' if body[middle] != 'B' else 'C'
    tampered = BROWSER_SECRET_PREFIX + body[:middle] + letter + body[middle + 1:]

    assert tampered != packed
    assert browser_secret_decrypt(tampered) == BROWSER_SECRET_UNREADABLE
    assert browser_secret_decrypt(BROWSER_SECRET_PREFIX + 'не base64') == BROWSER_SECRET_UNREADABLE
    assert browser_secret_decrypt(BROWSER_SECRET_PREFIX) == BROWSER_SECRET_UNREADABLE


def test_unfit_key_is_no_key_at_all(monkeypatch):
    for junk in ('', '   ', 'not-a-fernet-key', 'абе'):
        monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, junk)

        assert browser_secret_ready() is False
        with pytest.raises(RuntimeError):
            browser_secret_encrypt('hunter2')


def test_key_is_read_every_call_not_cached(monkeypatch):
    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(1))
    packed = browser_secret_encrypt('hunter2')

    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(2))

    assert browser_secret_decrypt(packed) == BROWSER_SECRET_UNREADABLE

    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(1))

    assert browser_secret_decrypt(packed) == 'hunter2'


def test_marker_version_is_part_of_the_format(key1):
    assert BROWSER_SECRET_PREFIX == 'enc:v1:'
    assert browser_secret_encrypt('hunter2').count(':') == 2


def test_working_key_is_reported(monkeypatch):
    monkeypatch.setenv(BROWSER_SECRET_ENV_KEY, _key(1))

    assert browser_secret_ready() is True
    assert secret._fernet() is not None
