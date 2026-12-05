"""Тесты `crypto_pow`: счёт ведущих нулевых битов sha256 и подбор nonce — офлайн.

sha256 считается локально, сети нет. Числа ведём не «как посчитал модуль», а
независимыми методами: захардкоженные замеры для конкретных строк и разбор digest в
битовую строку. Подбор сверяется с эталонными nonce (детерминированный перебор) и
пересчётом хеша в тесте.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

import crypto_.crypto_pow as pow_mod
from crypto_.crypto_pow import crypto_pow_leading_zero_bits, crypto_pow_solve

REPO = Path(__file__).resolve().parents[1]


# ————— счёт битов —————

def test_leading_zero_bits_pinned_payloads():
    """Замер заранее для конкретных строк: 0, 1, 2 ведущих нуля — как посчитано вне теста."""
    assert crypto_pow_leading_zero_bits('a') == 0
    assert crypto_pow_leading_zero_bits('ab') == 0
    assert crypto_pow_leading_zero_bits('DidIssuance1nonce') == 1
    assert crypto_pow_leading_zero_bits('hello') == 2


def test_leading_zero_bits_counts_bits_not_whole_bytes():
    """Digest `00c7…` (у payload `lead-439`) — ровно 8 бит, а не 8+ чего-то ещё."""
    assert crypto_pow_leading_zero_bits('lead-439') == 8


def test_leading_zero_bits_matches_bitstring_recount():
    """Счёт совпадает с прямым разбором sha256 в 256-битную строку на кучке payload."""
    for payload in ('', 'x', 'seed123', 'seed0', 'seed' * 10, 'Привет'):
        bits = '{:0256b}'.format(int.from_bytes(
            hashlib.sha256(payload.encode()).digest(), 'big'))
        assert crypto_pow_leading_zero_bits(payload) == len(bits) - len(bits.lstrip('0')), payload


def test_leading_zero_bits_all_zero_digest_counts_256(monkeypatch):
    """Ветка «digest из нулей»: 256, а не 0 — иначе challenge проходил бы всегда."""
    class _ZeroSha:
        @staticmethod
        def sha256(_data):
            return type('_D', (), {'digest': lambda self: b'\0' * 32})()

    monkeypatch.setattr(pow_mod, 'hashlib', _ZeroSha)
    assert crypto_pow_leading_zero_bits('что угодно') == 256


# ————— подбор nonce —————

def test_solve_matches_pinned_nonces():
    """Перебор детерминирован: для seed `x` эталонные nonce известны заранее."""
    assert crypto_pow_solve('x', 1) == '4'
    assert crypto_pow_solve('x', 10) == '1363'


def test_solve_with_zero_bits_returns_first_nonce():
    """bits=0 порогу удовлетворяет первая же попытка — nonce `0`."""
    assert crypto_pow_solve('любой seed', 0) == '0'


def test_solve_nonce_satisfies_independent_recount():
    """Собранный nonce держит порог по хешу, пересчитанному в тесте, а не тем же кодом."""
    for seed, bits in (('did:example:123', 9), ('qwe', 11)):
        nonce = crypto_pow_solve(seed, bits)
        digest = hashlib.sha256((seed + nonce).encode()).digest()
        value = int.from_bytes(digest, 'big')
        assert (256 - value.bit_length()) >= bits, (seed, bits, nonce)


def test_solve_concatenates_strings_not_bytes():
    """Правило challenge'а: sha256(seed + str(nonce)); hex-decode seed дал бы другой хеш."""
    seed = '1234'
    nonce = crypto_pow_solve(seed, 8)
    wrong = hashlib.sha256(bytes.fromhex(seed) + nonce.encode()).digest()
    right = hashlib.sha256((seed + nonce).encode()).digest()
    assert crypto_pow_leading_zero_bits(seed + nonce) >= 8
    # если бы склейка была байтовой, порог держал бы `wrong`, а не `right`:
    assert (256 - int.from_bytes(right, 'big').bit_length()) >= 8


def test_solve_raises_when_tries_exhausted():
    """Порог заведомо недостижим за лимит — RuntimeError с числом попыток в тексте."""
    with pytest.raises(RuntimeError) as err:
        crypto_pow_solve('seed', 64, max_tries=100)
    assert '100' in str(err.value)


# ————— CLI —————

def test_cli_solve_then_check_agree():
    """CLI: подбор печатает эталонный nonce и биты >= порога; --check тем же числом."""
    main = _cli('x', '--bits', '10')
    nonce, bits = main.stdout.split()
    assert main.returncode == 0 and nonce == '1363' and int(bits) >= 10
    check = _cli('x', '--check', nonce)
    assert check.returncode == 0 and check.stdout.strip() == bits


# ————— подставные —————


def _cli(*args) -> subprocess.CompletedProcess:
    """CLI модуля подпроцессом на этом же дереве — без сети и внешних файлов."""
    return subprocess.run(
        [sys.executable, '-m', 'crypto_.crypto_pow', *args],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
