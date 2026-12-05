"""Тесты `geo_address_style`: адрес одной строкой — разнообразие форм, доли, исключения.

Случайность подаётся через `rand=random.Random(seed)`: утверждения держатся
навсегда и не зависят от удачи. Ни сети, ни файлов — чистая сборка строки.
"""
import collections
import random

from geo_.geo_address_style import geo_address_style


def _many(seeds, street='вул. Теремська', house='12', flat='45', city=''):
    """Строка на каждом из seeds — один и тот же дом, разная рука писавшего."""
    return [geo_address_style(street, house, flat, city, random.Random(s))
            for s in range(seeds)]


# ————— пустые доводы —————

def test_empty_street_or_house_gives_empty_line():
    """Собирать не из чего — пустая строка, а не «вул. , 12» и не исключение."""
    for street, house in (('', '12'), ('вул. Миру', ''), (None, '12'),
                          ('  ', '12'), ('вул. Миру', None)):
        assert geo_address_style(street, house, '45', 'Київ') == '', (street, house)


# ————— постоянные части строки —————

def test_line_always_holds_name_and_number():
    """Как бы ни менялась форма, название улицы и номер дома в строке всегда."""
    for line in _many(300, city='Київ'):
        assert 'Теремська' in line and '12' in line, line
        assert not line.startswith(',') and '  ' not in line, line


def test_flat_absent_when_not_given():
    """Пустая квартира — частный дом: ни «кв.», ни номера квартиры в строке нет."""
    for line in _many(200, 'вул. Миру', '7', ''):
        assert line.endswith('7'), line
        assert 'кв' not in line and '45' not in line, line


def test_house_with_slash_never_gets_slash_flat():
    """Дому «53/80» форма «/45» запрещена: «53/80/45» читается как опечатка."""
    lines = _many(2000, 'вул. Кирилівська', '53/80', '45')
    assert all('53/80' in line for line in lines)
    assert not any('/45' in line for line in lines), 'слэш-форма при слэше в доме'
    assert all('45' in line for line in lines), 'квартира всё равно названа'


# ————— улицы с типом в конце —————

def test_tail_kind_street_is_not_touched():
    """«Андріївський узвіз» идёт как есть: тип после названия не переставляется."""
    for street in ('Андріївський узвіз', 'Паркова алея', 'Поліська дорога'):
        for line in _many(60, street, '20', ''):
            assert line.startswith(street), (street, line)
            assert 'вул' not in line, (street, line)


# ————— разнообразие и доли —————

def test_variety_on_many_addresses():
    """Один дом на 2000 seed'ов даёт десятки разных строк; частая форма — впереди."""
    counter = collections.Counter(_many(2000))
    assert len(counter) >= 40, len(counter)
    assert counter.most_common(1)[0][0] == 'вул. Теремська, 12, кв. 45'
    # самая редкая форма не может быть частой — иначе это не живой разброс, а пять равных
    assert counter.most_common(1)[0][1] > 2 * counter.most_common(2)[1][1]


def test_all_street_shapes_appear():
    """Все четыре способа написать тип улицы встречаются в потоке."""
    lines = _many(2000)
    assert any(line.startswith('вул. Теремська') for line in lines)   # short
    assert any(line.startswith('вулиця Теремська') for line in lines)  # long
    assert any(line.startswith('вул Теремська') for line in lines)    # bare
    assert any(line.startswith('Теремська') for line in lines)        # none
    assert any('вул.Теремська' in line for line in lines)             # забытый пробел


def test_long_shape_expands_abbreviation():
    """Вариант `long` раскрывает сокращение целиком, а не оставляет как есть."""
    lines = _many(3000, 'просп. Перемоги', '9', '')
    assert any('проспект Перемоги' in line for line in lines)


def test_city_is_rare_but_both_forms_appear():
    """Город в строке — редкость (не ноль и не треть); обе формы города в потоке."""
    lines = _many(2000, city='Київ')
    with_city = [line for line in lines if line.startswith(('Київ, ', 'м. Київ, '))]
    assert 0.03 < len(with_city) / len(lines) < 0.30, len(with_city) / len(lines)
    assert any(line.startswith('Київ, ') for line in with_city)
    assert any(line.startswith('м. Київ, ') for line in with_city)


def test_city_never_appears_when_not_given():
    """Пустой city — «не писать никогда»: города в строке нет ни при каком seed."""
    for line in _many(500, city=''):
        assert 'Київ' not in line, line


# ————— повторяемость —————

def test_same_seed_repeats_same_line():
    """`rand` — довод именно для повторяемости: тот же seed — та же строка."""
    first = geo_address_style('вул. Теремська', '12', '45', 'Київ', random.Random(7))
    second = geo_address_style('вул. Теремська', '12', '45', 'Київ', random.Random(7))
    assert first == second


def test_docstring_examples_hold():
    """Примеры из докстринга — живой контракт: эти seed'ы дают эти строки."""
    assert geo_address_style('вул. Теремська', '12', '45', 'Київ',
                             random.Random(3)) == 'Київ, вул. Теремська, 12, кв.45'
    assert geo_address_style('вул. Миру', '7', '', '',
                             random.Random(11)) == 'вул. Миру 7'
    assert geo_address_style('вул. Теремська', '12', '45', '',
                             random.Random(2)) == 'вул Теремська 12, кв. 45'
