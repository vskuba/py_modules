"""Тесты `text_cyrillic`: знак судится всем блоком U+0400–U+04FF, офлайн.

Модуль чистая функция над строкой — живых систем нет; проверяется ровно то,
зачем модуль написан: `[а-я]` пропускает `ё` и нерусские буквы, блок — нет.
"""
import re

from text_.text_cyrillic import TEXT_CYRILLIC_RE, text_cyrillic_has


def test_text_cyrillic_has_catches_yo_which_a_ya_range_misses():
    """`ё` уехала на U+0451: привычный `[а-яА-Я]` её не видит, модуль — видит."""
    assert re.search('[а-яА-Я]', 'ё') is None          # та самая неверная примета
    assert text_cyrillic_has('ещё') is True
    assert text_cyrillic_has('ЁЛКА') is True


def test_text_cyrillic_has_catches_non_russian_letters():
    """Украинские, белорусские и сербские буквы — тот же блок, тот же ответ."""
    for letter in 'іїєґўљњћј':
        assert text_cyrillic_has(f'ok {letter} ok') is True, letter


def test_text_cyrillic_has_whole_block_but_not_the_supplement():
    """Границы блока включительно; дополнение кириллицы (U+0500+) — намеренно вне."""
    assert text_cyrillic_has(chr(0x0400)) is True
    assert text_cyrillic_has(chr(0x04FF)) is True
    assert text_cyrillic_has(chr(0x0500)) is False


def test_text_cyrillic_has_false_on_latin_punctuation_and_empty():
    """Английский, типографика и пустота — False: чужих букв нет."""
    for text in ("I'm writing first because you liked me", '42!? — ok «» °', '', ' '):
        assert text_cyrillic_has(text) is False, text


def test_text_cyrillic_has_false_on_non_string():
    """Не строку не судят: ни `None`, ни байты, ни числа — только False."""
    for value in (None, b'\xd0\x9f\xd1\x80\xd0\xb8\xd0\xb2\xd0\xb5\xd1\x82', 42, ['привет']):
        assert text_cyrillic_has(value) is False, value


def test_text_cyrillic_has_marks_alphabet_not_language():
    """Цитата латиницей с фамилией кириллицей — кириллица есть, решение за зовущим."""
    assert text_cyrillic_has('Tolstoy wrote «Война и мир» in 1869') is True


def test_text_cyrillic_re_is_single_letter_class():
    """Сам регуляр — класс одного знака: любое вхождение длиной в один символ."""
    match = TEXT_CYRILLIC_RE.search('abc Ї def')
    assert match is not None and match.end() - match.start() == 1
