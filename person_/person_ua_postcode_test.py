"""Тесты `person_ua_postcode`: индекс по названию города, чистка мусора, apostrophe-варианты (офлайн).

Справочник — данные модуля, запросов наружу он не делает: проверяются разбор названия,
нормализация и обещание «неизвестный город — пустая строка, а не выдуманный индекс».
"""
import re
import sys

import pytest

import person_.person_ua_postcode as postcode_module
from person_.person_ua_postcode import PERSON_UA_POSTCODES, person_ua_postcode


# ————— lookup по справочнику —————

def test_known_cities_return_main_post_office():
    """Главные города — свои пять цифр, включая составное название и фамилию-ключ с апострофом."""
    for city, code in (('Київ', '01001'), ('Львів', '79000'), ('Харків', '61000'),
                       ('Кривий Ріг', '50000'), ("Кам'янець-Подільський", '32300'),
                       ('Буча', '08292')):
        assert person_ua_postcode(city) == code, city


def test_case_and_surrounding_spaces_do_not_matter():
    """Регистр и обрамляющие пробелы — те же пять цифр; латиница — чужая, пусто."""
    assert person_ua_postcode('київ') == '01001'
    assert person_ua_postcode('  КРИВИЙ РІГ  ') == '50000'
    assert person_ua_postcode('Kyiv') == ''


def test_city_prefix_words_are_stripped():
    """«м.», «смт», «с.», «сел.» — шум, на поиск индекса не влияющий."""
    for city, code in (('м. Львів', '79000'), ('м.Львів', '79000'), ('м. Київ', '01001'),
                       ('смт Бровари', '07400'), ('смт. Бровари', '07400'),
                       ('с. Рівне', '33000'), ('сел. Луцьк', '43000')):
        assert person_ua_postcode(city) == code, city


def test_parenthetical_district_is_dropped():
    """Скобки с районом в хвосте — тоже шум; вместе с префиксом — всё равно индекс."""
    assert person_ua_postcode('Київ (центр)') == '01001'
    assert person_ua_postcode('Львів (Шевченківський р-н)') == '79000'
    assert person_ua_postcode('м. Київ (Оболонський)') == '01001'


def test_apostrophe_variants_are_unified():
    """`'`, `’`, `ʼ` и backtick — одно и то же название: «Кам'янське» находится всегда."""
    for apostrophe in ("'", '\u2019', '\u02BC', '`'):
        assert person_ua_postcode(f'Кам{apostrophe}янське') == '51900', apostrophe


def test_unknown_or_blank_city_returns_empty_string():
    """Неизвестный город, пустая строка и None — пусто, а не выдуманный индекс."""
    assert person_ua_postcode('Мала Вільшанка') == ''
    assert person_ua_postcode('') == ''
    assert person_ua_postcode(None) == ''
    assert person_ua_postcode('12345') == ''


def test_reference_table_is_five_digit_and_normalized():
    """Данные справочника: пять цифр у каждого значения, ключ — строчный и без обрамления."""
    assert len(PERSON_UA_POSTCODES) >= 50
    assert all(re.fullmatch(r'\d{5}', code) for code in PERSON_UA_POSTCODES.values())
    assert all(key == key.strip() == key.lower() for key in PERSON_UA_POSTCODES)


def test_every_reference_city_round_trips_with_and_without_prefix():
    """Любой ключ справочника находится сам и с «м.» — мусорная чистка не ломает ни одного."""
    for city, code in PERSON_UA_POSTCODES.items():
        assert person_ua_postcode(city) == code, city
        assert person_ua_postcode(f'м. {city}') == code, city


@pytest.mark.xfail(strict=True, reason='BUG: регулярка PERSON_UA_POSTCODE_NOISE без IGNORECASE: '
                                       'строка «М. Львів» (префикс и город капсом, как в выгрузках) '
                                       'губит индекс, хотя докстринг обещает «как угодно»')
def test_uppercase_prefix_word_is_stripped_too():
    """«М. Львів» — тот же Львів, что и «м. Львів»: выгрузки верхним регистром не редки."""
    assert person_ua_postcode('М. Львів') == '79000'


# ————— CLI —————

def test_cli_prints_code_or_unknown_word(monkeypatch, capsys):
    """CLI по каждому городу: «город: индекс» либо «город: неизвестен», код возврата 0."""
    monkeypatch.setattr(sys, 'argv', ['person_.person_ua_postcode', 'Київ', 'Мала Вільшанка'])
    assert postcode_module._main() == 0
    assert capsys.readouterr().out.splitlines() == \
        ['Київ: 01001', 'Мала Вільшанка: неизвестен']
