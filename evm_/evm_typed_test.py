"""Тесты `evm_typed`: EIP-712 без eth_account — typeHash, домен, digest, encode (офлайн).

Константы сверяются с первоисточниками: typeHash домена — со спецификацией EIP-712,
typeHash'ы структур — с контрактом Circle (contracts/v2/EIP3009.sol), domainSeparator —
с примером «Ether Mail» из той же спецификации. Digest пересобирается в тесте независимым
keccak'ом по каноническому порядку полей: подмена порядка или префикса 0x1901 видна сразу.
"""
import subprocess
import sys
from pathlib import Path

import pytest
from Crypto.Hash import keccak

from evm_.evm_typed import (_encode, evm_typed_digest, evm_typed_domain,
                            evm_typed_type_hash)

REPO = Path(__file__).resolve().parents[1]

# Из спецификации EIP-712 (раздел про domainSeparator) и из Circle EIP3009.sol.
EIP712_DOMAIN_TYPEHASH = '0x8b73c3c69bb8fe3d512ecc4cf759cc79239f7b179b0ffacaa9a75d522b39400f'
ETHER_MAIL_SEPARATOR = '0xf2cee375fa42b42143804025fc449deafd50cc031ca257e0b194a650a912090f'
RECEIVE_TYPEHASH = '0xd099cc98ef71107a616c4f0f941f04c322d8e254fe26b3c6668db87aae413de8'
TRANSFER_TYPEHASH = '0x7c7c6cdb67a18743f49ec6fa9b35f50d52ed05cbed4cc592e13b44501c1a2267'
DOMAIN_SIG = 'EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)'
RECEIVE_TYPE = ('ReceiveWithAuthorization(address from,address to,uint256 value,'
                'uint256 validAfter,uint256 validBefore,bytes32 nonce)')
PAYMENT_TYPE = 'Payment(address payer,address payee,uint256 amount,bytes32 ref,bool memo)'


# ————— typeHash —————

def test_type_hash_matches_eip712_spec_constant():
    """typeHash домена — побайтово как в спецификации EIP-712: keccak канонической строки."""
    assert evm_typed_type_hash(DOMAIN_SIG) == EIP712_DOMAIN_TYPEHASH


def test_type_hash_matches_circle_contract_constants():
    """typeHash'ы Receive/TransferWithAuthorization — равны константам из EIP3009.sol Circle."""
    assert evm_typed_type_hash(RECEIVE_TYPE) == RECEIVE_TYPEHASH
    assert evm_typed_type_hash(
        RECEIVE_TYPE.replace('Receive', 'Transfer')) == TRANSFER_TYPEHASH


# ————— domainSeparator —————

def test_domain_separator_matches_spec_example():
    """Домен примера «Ether Mail» из EIP-712 — известный domainSeparator, а не самоподтверждение."""
    sep = evm_typed_domain('Ether Mail', '1', 1,
                           '0xCcCCccccCCCCcCCCCCCcCcCccCcCCCcCcccccccC')
    assert sep == ETHER_MAIL_SEPARATOR


def test_domain_separator_changes_with_chain_and_contract():
    """Смена chainId или контракта обязана двигать домен — иначе подпись уедет в чужой домен."""
    base = evm_typed_domain('USD Coin', '2', 8453,
                            '0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48')
    assert evm_typed_domain('USD Coin', '2', 1,
                            '0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48') != base
    assert evm_typed_domain('USD Coin', '2', 8453,
                            '0x' + 'ab' * 20) != base
    assert base == evm_typed_domain('USD Coin', '2', 8453,
                                    '0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48')  # детерминизм


# ————— digest —————

def test_digest_rebuilds_1901_prefix_and_canonical_field_order():
    """Digest = keccak(0x1901 ‖ домен ‖ keccak(typeHash ‖ слова полей)); пересборка — своим keccak'ом."""
    fields = {'amount': 2800000,            # порядок вставки словаря — намеренно не по типу
              'ref': '0x' + 'ab' * 32,
              'memo': True,
              'payer': '0x2c7536E3605D9C16a7a3D7b1898e529396a65c23',
              'payee': '0x356b4D2c8F3B9e2d1e1A0eF0c8b5cB1aE6F0d123'}
    got = evm_typed_digest(PAYMENT_TYPE, fields, ETHER_MAIL_SEPARATOR)
    assert got == _ref_digest(PAYMENT_TYPE, [
        ('address', fields['payer']), ('address', fields['payee']),
        ('uint256', fields['amount']), ('bytes32', fields['ref']),
        ('bool', fields['memo'])], ETHER_MAIL_SEPARATOR)


def test_digest_field_order_follows_type_signature_not_dict():
    """Порядок задаёт строка типа: dict с обратным порядком вставки даёт тот же digest, swap в типе — другой."""
    fields = {'payer': '0x2c7536E3605D9C16a7a3D7b1898e529396a65c23',
              'payee': '0x356b4D2c8F3B9e2d1e1A0eF0c8b5cB1aE6F0d123',
              'amount': 1, 'ref': '0x' + 'ab' * 32, 'memo': False}
    reversed_dict = {k: fields[k] for k in reversed(list(fields))}
    assert evm_typed_digest(PAYMENT_TYPE, reversed_dict, ETHER_MAIL_SEPARATOR) == \
        evm_typed_digest(PAYMENT_TYPE, fields, ETHER_MAIL_SEPARATOR)
    broken = PAYMENT_TYPE.replace('address payer,address payee',
                                  'address payee,address payer')
    assert evm_typed_digest(broken, fields, ETHER_MAIL_SEPARATOR) != \
        evm_typed_digest(PAYMENT_TYPE, fields, ETHER_MAIL_SEPARATOR)


def test_digest_missing_field_names_the_field():
    """Нет значения для поля типа — KeyError с его именем: подписывать неполным — сбой, не тишина."""
    with pytest.raises(KeyError, match='owner'):
        evm_typed_digest('Permit(address owner,uint256 value)', {'value': 1},
                         ETHER_MAIL_SEPARATOR)


# ————— encode полей —————

def test_encode_bool_and_numeric_forms():
    """bool — 0/1 словом; uint принимает и int, и цифровую строку; address — hex в любое."""
    assert _encode('bool', True) == (1).to_bytes(32, 'big')
    assert _encode('bool', 0) == (0).to_bytes(32, 'big')
    assert _encode('uint256', '123') == _encode('uint256', 123)
    assert _encode('uint128', 7) == (7).to_bytes(32, 'big')
    assert _encode('address', '0xAB' + '00' * 19) == (int('0xAB' + '00' * 19, 16)).to_bytes(32, 'big')
    assert _encode('bytes32', '0x' + '11' * 32) == bytes.fromhex('11' * 32)
    assert _encode('bytes32', b'11' * 32) == bytes.fromhex('11' * 32)
    assert _encode('string', 'USD Coin') == _ref_keccak(b'USD Coin')


def test_encode_rejects_unsupported_type():
    """Неизвестный тип — ValueError с именем: молча проглотить поле дороже, чем осыпаться."""
    with pytest.raises(ValueError, match='bytes1'):
        _encode('bytes1', '0x11')


@pytest.mark.xfail(strict=True, reason='BUG: _encode("bytes32", hex) не доводит до 32 байт: '
                                       'короткий even-hex даёт 31 байт (тихий сдвиг слов), '
                                       'odd-hex — ValueError; нужно левое дополнение нулями')
def test_bytes32_hex_must_be_left_padded_to_thirty_two_bytes():
    """bytes32 по EIP-712 — значение, дополненное слева нулями; hex без ведущих нулей не исключение."""
    assert _encode('bytes32', '0x' + 'ab' * 31) == (int('ab' * 31, 16)).to_bytes(32, 'big')
    assert _encode('bytes32', '0xa' + 'ab' * 31) == (int('a' + 'ab' * 31, 16)).to_bytes(32, 'big')


@pytest.mark.xfail(strict=True, reason='BUG: _encode("bytes", bytes) отдаёт значение как есть вместо '
                                       'keccak(value) и ломает длину слов structHash')
def test_bytes_field_hashes_value_not_stuffs_it_whole():
    """Поле типа bytes кодируется как keccak от значения (EIP-712), а не сырыми байтами."""
    assert _encode('bytes', b'\x01\x02') == _ref_keccak(b'\x01\x02')


@pytest.mark.xfail(strict=True, reason='BUG: _encode для intNNN берёт to_bytes без signed=True — '
                                       'отрицательный int256 осыпается OverflowError вместо two\'s complement')
def test_negative_int256_encodes_two_complement():
    """int256 = −1 по EIP-712 — слово из ff; сейчас — OverflowError."""
    assert _encode('int256', -1) == b'\xff' * 32


# ————— CLI —————

def test_cli_typehash_prints_hash():
    """Дым CLI: `python -m evm_.evm_typed typehash …` печатает тот же typeHash, что и API."""
    proc = subprocess.run(
        [sys.executable, '-m', 'evm_.evm_typed', 'typehash', DOMAIN_SIG],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == EIP712_DOMAIN_TYPEHASH


# ————— подставное и справочное —————

def _ref_keccak(data: bytes) -> bytes:
    h = keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def _ref_word(t: str, v) -> bytes:
    if t == 'address':
        return int(v, 16).to_bytes(32, 'big')
    if t == 'bytes32':
        return bytes.fromhex(v[2:]).rjust(32, b'\x00')
    if t == 'bool':
        return (1 if v else 0).to_bytes(32, 'big')
    if t.startswith('uint'):
        return int(v).to_bytes(32, 'big')
    raise AssertionError(f'референс не знает тип {t}')


def _ref_digest(type_sig: str, words: list, domain_sep: str) -> str:
    struct = _ref_keccak(_ref_keccak(type_sig.encode())
                        + b''.join(_ref_word(t, v) for t, v in words))
    return '0x' + _ref_keccak(b'\x19\x01' + bytes.fromhex(domain_sep[2:]) + struct).hex()
