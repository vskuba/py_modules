"""Тесты `text_emoji`: починка разобранных пар (`ὠ9` → 😉) — офлайн, чистая строка.

Проверяется арифметика сборки номера назад, границы диапазона голов и обещание
не трогать текст, где чинить нечего (тот же объект).
"""
from text_.text_emoji import text_emoji_fix, text_emoji_same


def test_text_emoji_fix_restores_winking_face():
    """`U+1F60` + '9' — та самая пара из заголовка модуля: обратно U+1F609."""
    assert text_emoji_fix('talking? ' + chr(0x1F60) + '9') == 'talking? \U0001F609'


def test_text_emoji_fix_uppercase_and_lowercase_tail():
    """Пятая цифра номера — в любой раскладке: и `ὄD`, и строчная."""
    assert text_emoji_fix(chr(0x1F44) + 'D') == '\U0001F44D'          # 👍
    assert text_emoji_fix(chr(0x1F04) + 'd') == chr(0x1F04D)          # та же арифметика строчными


def test_text_emoji_fix_boundaries_of_head_range():
    """Головы 0x1F00 и 0x1FAF — включительно: номера U+1F000 и U+1FAFF."""
    assert text_emoji_fix(chr(0x1F00) + '0') == chr(0x1F000)
    assert text_emoji_fix(chr(0x1FAF) + 'F') == chr(0x1FAFF)


def test_text_emoji_fix_head_above_range_untouched():
    """Хвост греческого (0x1FB0+) — не эмодзи-номер, разворачивать нельзя."""
    mangled = chr(0x1FB0) + 'F'
    assert text_emoji_fix(mangled) == mangled


def test_text_emoji_fix_head_without_hex_tail_untouched():
    """Голова без хвоста (или с не-цифрой) — это настоящий знак, не пара."""
    for tail in ('', '!', 'g', ' ', '-'):
        assert text_emoji_fix(chr(0x1F60) + tail) == chr(0x1F60) + tail, tail


def test_text_emoji_fix_several_pairs_in_one_line():
    """Несколько пар в строке — каждая собрана на своё место, порядок цел."""
    line = chr(0x1F60) + '9' + ' ok ' + chr(0x1F44) + 'D' + '!'
    assert text_emoji_fix(line) == '\U0001F609 ok \U0001F44D!'


def test_text_emoji_fix_returns_same_object_when_clean():
    """Нечего чинить — тот же объект, без пересборки: звать дёшево."""
    for clean in ('ok', 'no emoji here — just text «»', ''):
        assert text_emoji_fix(clean) is clean


def test_text_emoji_fix_non_string_returned_as_is():
    """Не строку не трогаем вовсе: `None` и число уходят как пришли."""
    for value in (None, 42):
        assert text_emoji_fix(value) is value


def test_text_emoji_fix_is_idempotent():
    """Починенный текст — уже чист: второй проход ничего не меняет и не пересобирает."""
    fixed = text_emoji_fix(chr(0x1F60) + '9' + chr(0x1F44) + 'D')
    assert fixed == '\U0001F609\U0001F44D'
    assert text_emoji_fix(fixed) is fixed


def test_text_emoji_same_is_the_one_door():
    """`text_emoji_same` сегодня — это `text_emoji_fix` без сюрпризов."""
    assert text_emoji_same('hi ' + chr(0x1F60) + '9') == 'hi \U0001F609'
    assert text_emoji_same('plain') == 'plain'
