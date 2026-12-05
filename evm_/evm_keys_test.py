"""Тесты `evm_keys`: чистый secp256k1 — адрес, подпись digest'а, recovery (офлайн).

Кривая настоящая, сеть не нужна: адреса сверяются с известными векторами и с независимой
реализацией secp256k1 из OpenSSL (cryptography), подпись — верификацией в той же
библиотеке, арифметика точек — свойствами группы (G, −G, порядок n). Сами моки не
проверяются: проверяется, что подписанный digest восстанавливается в адрес ключа.
"""
import pytest
from Crypto.Hash import keccak
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (Prehashed,
                                                             encode_dss_signature)

from evm_.evm_keys import (EVM_KEYS_G, EVM_KEYS_N, EVM_KEYS_P, _add, _double,
                           _mul, _recover, _y_of_x, evm_keys_address, evm_keys_sign)

# Публичный вектор: ключ 1 и «жёлтобумажный» ключ (example из Ethereum docs).
PRIV_ONE = 1
PRIV_YC = 0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318
ADDR_ONE = '0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf'
ADDR_YC = '0x2c7536E3605D9C16a7a3D7b1898e529396a65c23'


# ————— адрес —————

def test_address_of_key_one_is_known_vector():
    """Ключ 1 — широко известный адрес с EIP-55 смешением регистра; hex-форма равна int-форме."""
    assert evm_keys_address(PRIV_ONE) == ADDR_ONE
    assert evm_keys_address('0x' + '00' * 31 + '01') == ADDR_ONE


def test_address_matches_openssl_secp256k1():
    """Тот же адрес, что рисует OpenSSL: точка = priv·G, адрес = keccak(X‖Y)[-20:]."""
    nums = ec.derive_private_key(PRIV_YC, ec.SECP256K1()).public_key().public_numbers()
    expect = '0x' + _keccak(nums.x.to_bytes(32, 'big') + nums.y.to_bytes(32, 'big'))[-20:].hex()
    assert evm_keys_address(PRIV_YC).lower() == expect


def test_address_is_eip55_checksummed_not_lowercase():
    """EIP-55: буквы в разбросе регистра — если хеш-смешивание сломано, адрес станет строчным."""
    assert evm_keys_address(PRIV_YC) == ADDR_YC
    assert evm_keys_address(PRIV_ONE) != ADDR_ONE.lower()


# ————— подпись —————

def test_signature_verifies_independent_library():
    """r,s проходят проверку OpenSSL над тем же digest'ом; v 27/28, s нормализован в low-s."""
    digest = _keccak(b'evm_keys test digest')
    sig = evm_keys_sign(PRIV_YC, digest)
    pub = ec.derive_private_key(PRIV_YC, ec.SECP256K1()).public_key()
    pub.verify(encode_dss_signature(int(sig['r'], 16), int(sig['s'], 16)),
               digest, ec.ECDSA(Prehashed(hashes.SHA256())))     # InvalidSignature = fail
    assert sig['v'] in (27, 28)
    assert int(sig['s'], 16) <= EVM_KEYS_N // 2
    assert sig['signer'] == evm_keys_address(PRIV_YC) == sig['recovered']


def test_sign_accepts_hex_forms_of_key_and_digest():
    """int/bytes и hex-строки (с 0x и без) — эквивалентные входы; самопроверка та же."""
    digest = _keccak(b'hex forms')
    sig_a = evm_keys_sign(PRIV_ONE, digest)
    sig_b = evm_keys_sign(hex(PRIV_ONE), digest.hex())
    sig_c = evm_keys_sign('0x' + '00' * 31 + '01', '0x' + digest.hex())
    assert sig_a['signer'] == sig_b['signer'] == sig_c['signer'] == ADDR_ONE
    assert all(s['signer'].lower() == s['recovered'].lower() for s in (sig_a, sig_b, sig_c))


def test_sign_recovers_signer_over_many_digests():
    """На серии digest'ов recovery-id находится всегда: recovered == signer для каждого."""
    for i in range(4):
        sig = evm_keys_sign(PRIV_YC, _keccak(b'digest #%d' % i))
        assert sig['recovered'] == sig['signer'], f'digest #{i}'


def test_recover_maps_signature_back_to_public_point():
    """Q = r⁻¹(sR − zG): _recover с rec=v−27 возвращает точку публичного ключа."""
    digest = _keccak(b'point roundtrip')
    sig = evm_keys_sign(PRIV_ONE, digest)
    q = _recover(int.from_bytes(digest, 'big'), int(sig['s'], 16), int(sig['r'], 16),
                 sig['v'] - 27)
    assert q == _mul(PRIV_ONE, EVM_KEYS_G)


# ————— арифметика точек —————

def test_infinity_is_identity_and_negation_sums_to_it():
    """None — ноль группы; P + (−P) = None; −P та же x, дополненная y."""
    p = _mul(5, EVM_KEYS_G)
    assert _mul(0, EVM_KEYS_G) is None
    assert _add(None, p) == p and _add(p, None) == p
    assert _add(p, (p[0], (EVM_KEYS_P - p[1]) % EVM_KEYS_P)) is None


def test_double_equals_add_with_itself():
    """Удвоение совпадает с прибавлением точки к себе — наклон 3x² проверен на живом примере."""
    p = _mul(3, EVM_KEYS_G)
    assert _double(p) == _add(p, p) == _mul(6, EVM_KEYS_G)
    assert _double(EVM_KEYS_G) == _mul(2, EVM_KEYS_G)


def test_multiply_by_curve_order_gives_infinity():
    """n·G = None: арифметика согласована с порядком группы — грубая ошибка в p/n это ломает."""
    assert _mul(EVM_KEYS_N, EVM_KEYS_G) is None


def test_small_multiples_match_openssl():
    """5·G и 7·G пиксель-в-пиксель с OpenSSL — независимая реализация той же кривой."""
    for k in (5, 7):
        nums = ec.derive_private_key(k, ec.SECP256K1()).public_key().public_numbers()
        assert _mul(k, EVM_KEYS_G) == (nums.x, nums.y)


def test_y_of_x_returns_on_curve_points_for_both_parities():
    """Обе чётности y при x у G — точки кривой (y² = x³+7) и зеркальны: база для recovery-id."""
    x = EVM_KEYS_G[0]
    y_even, y_odd = _y_of_x(x, False), _y_of_x(x, True)
    assert (y_even * y_even - x**3 - 7) % EVM_KEYS_P == 0
    assert (y_odd * y_odd - x**3 - 7) % EVM_KEYS_P == 0
    assert (y_even + y_odd) % EVM_KEYS_P == 0


# ————— справочное —————


def _keccak(data: bytes) -> bytes:
    h = keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()
