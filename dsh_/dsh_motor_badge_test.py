"""Тесты значка мотора: цифра на цветной плашке, цвет — по кругу палитры, мусор — серая «?».

Логика вся чистая, без терминала: проверяются готовые ANSI-строки, порядок палитры и
её оборот на номере за концом.
"""
from dsh_.dsh_motor_badge import DSH_MOTOR_BADGE_ASK, DSH_MOTOR_BADGE_COLORS, dsh_motor_badge, \
    dsh_motor_badge_ask


def test_badge_is_digit_on_its_palette_color():
    """Мотор N — своя цифра на цвете N-го круга палитры; конец — полный сброс цвета."""
    assert dsh_motor_badge(1) == f'\x1b[1;38;5;16;48;5;{DSH_MOTOR_BADGE_COLORS[0]}m1\x1b[0m'
    assert dsh_motor_badge(2) == f'\x1b[1;38;5;16;48;5;{DSH_MOTOR_BADGE_COLORS[1]}m2\x1b[0m'
    assert dsh_motor_badge(5).endswith('\x1b[0m')
    # цвет и цифра идут в одной плашке: разбор статусной строки ищет их вместе
    assert f'48;5;{DSH_MOTOR_BADGE_COLORS[4]}m5' in dsh_motor_badge(5)


def test_palette_wraps_around_past_its_end():
    """Номер за концом палитры берёт цвет по кругу: 9-й — цвет 1-го, цифра своя."""
    assert dsh_motor_badge(9) == f'\x1b[1;38;5;16;48;5;{DSH_MOTOR_BADGE_COLORS[0]}m9\x1b[0m'


def test_numeric_string_and_float_become_the_number():
    """Число в любой записи — тот же значок: строка разбирается, дробь берётся целая часть."""
    assert dsh_motor_badge('3') == dsh_motor_badge(3)
    assert dsh_motor_badge(2.9) == dsh_motor_badge(2)


def test_not_a_number_is_gray_question():
    """None, текст — серая плашка с «?»: статусная строка не должна падать на мусоре."""
    gray = f'\x1b[1;38;5;16;48;5;245m?\x1b[0m'
    for junk in (None, 'x', '', {}):
        assert dsh_motor_badge(junk) == gray


def test_ask_badge_is_orange_question():
    """Знак «ждёт ответа» — стабильная константа на оранжевом: по ней строка её мигает."""
    assert dsh_motor_badge_ask() == DSH_MOTOR_BADGE_ASK
    assert '48;5;208m?' in DSH_MOTOR_BADGE_ASK
    assert DSH_MOTOR_BADGE_ASK.endswith('\x1b[0m')
