"""Тесты `phone_country`: канон номера, код оператора, генератор живого UA-номера, CLI — офлайн.

Здесь вся логика чистая: разбор строки в канон и выдача номера. Сети, базы и телефона
требовать не за чем — только seeded-случайность для воспроизводимости генератора и
runpy для прогона CLI как `__main__`.
"""
import json
import random
import re
import runpy
import sys

import pytest

import phone_.phone_country as pc
from phone_.phone_country import PHONE_UA_OPERATORS, phone_parse, phone_ua_make

# канонный мобильный: +380, настоящий код из таблицы (без ведущего 0), 7 цифр абонента
UA_SHAPE = re.compile(r'^\+380(' + '|'.join(c[1:] for c in PHONE_UA_OPERATORS) + r')\d{7}$')


# ————— разбор в канон —————

def test_parse_canonical_ua_number_stays_whole():
    """Готовый канон проходит сквозь руки не меняясь, код оператора вынут."""
    assert phone_parse('+380671234567') == {
        'phone': '+380671234567', 'operator_code': '067', 'valid': True}


def test_parse_local_ua_form_gets_country_code():
    """Местный вид `0XX…` (10 цифр) разворачивается в +380 без потери цифр."""
    assert phone_parse('0671234567')['phone'] == '+380671234567'
    got = phone_parse('050 123 45 67')
    assert got == {'phone': '+380501234567', 'operator_code': '050', 'valid': True}


def test_parse_strips_separators_and_tel_prefix():
    """Пробелы, черточки, скобки и `tel:` — шум: остаются только цифры."""
    assert phone_parse('(067) 123-45-67')['phone'] == '+380671234567'
    assert phone_parse('380-67-123-45-67')['phone'] == '+380671234567'
    assert phone_parse('tel:+380671234567') == {
        'phone': '+380671234567', 'operator_code': '067', 'valid': True}


def test_parse_without_plus_is_still_canonical():
    """`380…` без плюса — те же цифры, тот же канон."""
    assert phone_parse('380671234567')['phone'] == '+380671234567'


@pytest.mark.parametrize('raw, canonical', [
    ('+4712345678', '+4712345678'),        # норвежский
    ('+998 90 123 45 67', '+998901234567'),  # узбекский
    ('+1 234 567 890', '+1234567890'),      # с другой страной
])
def test_parse_foreign_number_canonical_but_not_ua(raw, canonical):
    """Чужой стране канон кладётся, но кода из украинской таблицы и `valid` нет."""
    got = phone_parse(raw)
    assert got['phone'] == canonical
    assert got['operator_code'] == '' and got['valid'] is False


@pytest.mark.parametrize('raw', ['', 'не номер', 'абвгд'])
def test_parse_without_digits_is_empty_no_raise(raw):
    """Из строки без цифр не выжимается ничего: пустой канон, не исключение."""
    assert phone_parse(raw) == {'phone': '', 'operator_code': '', 'valid': False}


def test_parse_short_ua_fragment_canonical_but_invalid():
    """Обрубок `38067` канонится (это те же цифры), но номером не считается."""
    got = phone_parse('38067')
    assert got == {'phone': '+38067', 'operator_code': '', 'valid': False}


def test_parse_landline_shape_valid_by_documented_rule():
    """`valid` — про форму (ровно +380 и 12 цифр), а не про membership в таблице
    мобильных: киевский горкод `044…` проходит как валидный UA-номер — так и задокументировано."""
    got = phone_parse('0441234567')
    assert got == {'phone': '+380441234567', 'operator_code': '044', 'valid': True}


def test_parse_long_leading_zero_is_not_rewritten():
    """13+ цифр с нулём (`00380…`) — не местный 10-значный вид: разворот 380 не срабатывает."""
    got = phone_parse('00380671234567')
    assert got == {'phone': '+00380671234567', 'operator_code': '', 'valid': False}


# ————— генератор живого номера —————

def test_make_number_matches_canonical_and_real_codes():
    """Сгенерированный номер — канонный мобильный: форма + код из плана нумерации."""
    for seed in range(50):
        made = phone_ua_make(random.Random(seed))
        assert UA_SHAPE.match(made), (seed, made)
        got = phone_parse(made)
        assert got['valid'] is True and got['phone'] == made
        assert got['operator_code'] in PHONE_UA_OPERATORS, made


def test_make_never_emits_landline_or_service_codes():
    """Городские (`044`, `056`) и сервисные (`0800`) в выдаче генератора не встречаются."""
    codes = {phone_ua_make(random.Random(s))[4:6] for s in range(300)}
    assert codes <= {c[1:] for c in PHONE_UA_OPERATORS}
    assert {'44', '56'} & codes == set()


def test_make_reproducible_with_seeded_rand():
    """Свой `rand` с тем же зерном — тот же номер; подряд двумя — разные."""
    assert phone_ua_make(random.Random(7)) == phone_ua_make(random.Random(7))
    rand = random.Random(7)
    assert phone_ua_make(rand) != phone_ua_make(rand)


def test_make_without_rand_is_valid_ua_number():
    """Без своего `rand` генератор берёт общий `random` — форма та же."""
    for _ in range(20):
        assert phone_parse(phone_ua_make())['valid'] is True


# ————— CLI —————

def _cli(monkeypatch, capsys, argv):
    """Прогон модуля как `__main__` (как обёртка проекта через runpy); stdout — JSON наружу.

    У `phone_country` main не зовёт `sys.exit` — успешный прогон просто возвращается,
    потому SystemExit тут не ждём: его отсутствие и есть код 0.
    """
    sys.modules.pop('phone_.phone_country', None)
    monkeypatch.setattr(sys, 'argv', ['phone_country', *argv])
    runpy.run_module('phone_.phone_country', run_name='__main__')
    return json.loads(capsys.readouterr().out)


def test_cli_parse_mode_prints_canonical_json(monkeypatch, capsys):
    """CLI разбором: по каждому входу объект канона, мусор — пустой канон."""
    out = _cli(monkeypatch, capsys, ['+380671234567', '050 123 45 67', 'привет'])
    assert out[0] == {'phone': '+380671234567', 'operator_code': '067', 'valid': True}
    assert out[1] == {'phone': '+380501234567', 'operator_code': '050', 'valid': True}
    assert out[2] == {'phone': '', 'operator_code': '', 'valid': False}


def test_cli_make_mode_prints_n_numbers(monkeypatch, capsys):
    """`--make 3` — список из трёх канонных мобильных, а не разбор пустоты."""
    out = _cli(monkeypatch, capsys, ['--make', '3'])
    assert len(out) == 3 and all(UA_SHAPE.match(n) for n in out)


def test_cli_no_args_prints_empty_list(monkeypatch, capsys):
    """Без аргументов и без `--make` — пустой список, код 0, а не ошибка."""
    assert _cli(monkeypatch, capsys, []) == []


def test_module_keeps_one_country_and_full_mobile_table():
    """Константы — опора разбора и генератора: страна 380, таблица из 18 кодов 0XX."""
    assert pc.PHONE_UA_COUNTRY == '380'
    assert len(PHONE_UA_OPERATORS) == 18
    assert all(re.fullmatch(r'0\d{2}', c) for c in PHONE_UA_OPERATORS)
    assert len(set(PHONE_UA_OPERATORS)) == 18
