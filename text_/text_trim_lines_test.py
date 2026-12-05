"""Тесты `text_trim_lines`: предел считается по целым строкам с переводами — офлайн.

Главное обещание модуля — не резать строку на полуслове; проверяется учёт
переводов строк в квоте, крайние случаи и то, что текст внутри предела
возвращается как есть (с краями, снятыми `strip`).
"""
import pytest

from text_.text_trim_lines import text_trim_lines


def test_text_trim_lines_text_inside_limit_returned_stripped():
    """Всё влезло — только `strip` по краям, внутренние переводы целы."""
    assert text_trim_lines('  привет мир  ', 100) == 'привет мир'
    assert text_trim_lines('a\nb\n', 10) == 'a\nb'


def test_text_trim_lines_empty_and_none_are_legal_input():
    """`None` и пустое — законный ввод: пустая строка, не исключение."""
    assert text_trim_lines(None, 5) == ''
    assert text_trim_lines('', 5) == ''


def test_text_trim_lines_whole_lines_only_first_lines_kept():
    """Хвост отброшен целиком, целые строки с начала — до предела."""
    text = 'ab\ncd\nef'
    assert text_trim_lines(text, 8) == 'ab\ncd\nef'    # ровно влезает (len == limit)
    assert text_trim_lines(text, 6) == 'ab\ncd'
    assert text_trim_lines(text, 3) == 'ab'


def test_text_trim_lines_newlines_counted_in_quota():
    """Перевод строки стоит знака: между оставленными он посчитан (docstring)."""
    # 'abc' + '\n' + 'de' = 6 знаков; в предел 6 не влезает вторая — только 'abc'.
    assert text_trim_lines('abc\nde', 5) == 'abc'
    assert text_trim_lines('abc\nde', 6) == 'abc\nde'


def test_text_trim_lines_first_line_longer_than_limit_gives_empty():
    """Оборачивать первую строку нельзя — пустота вместо половины (заголовок модуля)."""
    assert text_trim_lines('abcdef\ncd', 3) == ''
    assert text_trim_lines('abcd\nef', 2) == ''


def test_text_trim_lines_zero_limit_gives_empty():
    """Предел 0 — не помещается ничего, и это не деление и не падение."""
    assert text_trim_lines('a\nb', 0) == ''


def test_text_trim_lines_number_becomes_its_text():
    """Не строку модуль приводит `str` — число 42 — это '42' (docstring про ввод)."""
    assert text_trim_lines(42, 5) == '42'


@pytest.mark.xfail(strict=True,
                   reason='BUG: первой строке засчитывается перевод строки, которого перед ней '
                          'нет: строка длины ровно limit отбрасывается, хотя по docstring '
                          'пустота — только когда первая строка ДЛИННЕЕ предела')
def test_text_trim_lines_first_line_exactly_limit_fits():
    """Первая строка равна пределу — влезает целиком, без правого обрезания."""
    assert text_trim_lines('abcd\nef', 4) == 'abcd'
