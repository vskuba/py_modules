"""Тесты `cronicle_shift`: смена ↔ перечень Cronicle в оба конца — чистая логика, без сети.

Главное, за чем следим: шаг — час, правая граница смены открыта, половинчатый час
входит в расписание только своим началом, пустое расписание — отказ, а не `{}`.
"""
import pytest

from cronicle_.cronicle_shift import cronicle_shift_minute, cronicle_shift_rows, cronicle_shift_timing


# ————— смена → расписание —————

def test_shift_maps_whole_hours_right_open():
    """«09:00 → 18:00» — часы 9…17: граница открыта, запуск в 18:00 не входит."""
    assert cronicle_shift_timing([{'from': '09:00', 'to': '18:00'}]) == {
        'hours': [9, 10, 11, 12, 13, 14, 15, 16, 17], 'minutes': [0]}


def test_partial_hour_joins_only_by_its_start():
    """Смена «09:30 → 12:00»: час 9 начинается до смены и выстрелил бы раньше — вне."""
    assert cronicle_shift_timing([{'from': '09:30', 'to': '12:00'}])['hours'] == [10, 11]


def test_shift_from_midnight():
    """Ноль часов — обычный час: «00:00 → 03:00» это часы 0, 1, 2."""
    assert cronicle_shift_timing([{'from': '00:00', 'to': '03:00'}])['hours'] == [0, 1, 2]


def test_overlapping_shifts_merge_into_one_hour_set():
    """Две смены накрыли один час дважды — запуск всё равно один: часы множеством."""
    assert cronicle_shift_timing([{'from': '09:00', 'to': '12:00'},
                                  {'from': '11:00', 'to': '14:00'}])['hours'] == \
        [9, 10, 11, 12, 13]


def test_two_shifts_day_and_night():
    """Несколько смен складываются в один перечень часов по возрастанию."""
    assert cronicle_shift_timing([{'from': '22:00', 'to': '24:00'},
                                  {'from': '08:00', 'to': '09:00'}])['hours'] == [8, 22, 23]


def test_minute_goes_into_schedule_as_is():
    """Минута запуска — одна на весь перечень, приходит в `minutes` как передана."""
    assert cronicle_shift_timing([{'from': '10:00', 'to': '11:00'}], minute=30) == \
        {'hours': [10], 'minutes': [30]}


def test_no_shifts_is_refusal_not_empty_timing():
    """Пустой перечень для Cronicle значит «каждую минуту» — отдавать его нельзя."""
    for rows in ([], None, [{}]):
        with pytest.raises(ValueError, match='смен нет'):
            cronicle_shift_timing(rows)


def test_shift_shorter_than_hour_names_its_own_reason():
    """Смена «09:30 → 09:45» не накрывает ни одного начала часа — отказ про длину."""
    with pytest.raises(ValueError, match='короче часа'):
        cronicle_shift_timing([{'from': '09:30', 'to': '09:45'}])


def test_broken_rows_are_skipped_valid_one_counts():
    """Мусор в строках (нет поля, без минут, обратный порядок) — мимо; валидная работает."""
    assert cronicle_shift_timing([{'from': None, 'to': '10:00'},
                                  {'from': 'abc', 'to': '10:00'},
                                  {'from': '22:00', 'to': '02:00'},   # через полночь: stop <= start
                                  {'from': '10:00', 'to': '11:00'}])['hours'] == [10]


def test_garbage_only_rows_say_no_shifts():
    """Если после отбраковки строк не осталось ни одной — это «смен нет», не «короче часа»."""
    with pytest.raises(ValueError, match='смен нет'):
        cronicle_shift_timing([{'from': '22:00', 'to': '02:00'}, {'from': '9', 'to': '10'}])


# ————— расписание → смена —————

def test_hours_merge_into_single_shift():
    """Часы 9…17 читаются одной сменой «09:00 → 18:00»: правая граница — час после."""
    assert cronicle_shift_rows({'hours': list(range(9, 18))}) == \
        [{'from': '09:00', 'to': '18:00'}]


def test_gap_splits_into_two_shifts():
    """Разрыв в часах — две смены; сутки кончаются отметкой `24:00`, не `00:00`."""
    assert cronicle_shift_rows({'hours': [0, 1, 22, 23]}) == \
        [{'from': '00:00', 'to': '02:00'}, {'from': '22:00', 'to': '24:00'}]


def test_full_day_is_one_shift_over_midnight():
    """Все 24 часа — смена «00:00 → 24:00»: правый край суток не превращается в ноль."""
    assert cronicle_shift_rows({'hours': list(range(0, 24))}) == \
        [{'from': '00:00', 'to': '24:00'}]


def test_empty_timing_is_empty_not_a_full_day():
    """Пустой перечень — «каждый час», а не сутка: ленте показывать нечего, пустой список."""
    assert cronicle_shift_rows({}) == []
    assert cronicle_shift_rows(None) == []
    assert cronicle_shift_rows({'hours': []}) == []
    assert cronicle_shift_rows({'hours': None}) == []


def test_hours_are_deduped_sorted_and_sanitized():
    """Повторы и мусор в перечне: строки-цифры принимаем, букву и 25-й час — нет."""
    assert cronicle_shift_rows({'hours': ['10', 9, 9, ' x', 25]}) == \
        [{'from': '09:00', 'to': '11:00'}]


# ————— минута —————

def test_minute_first_of_the_list():
    """Одна минута — она и есть; несколько — наименьшая; нет — начало часа."""
    assert cronicle_shift_minute({'minutes': [30]}) == 30
    assert cronicle_shift_minute({'minutes': [45, 15]}) == 15
    assert cronicle_shift_minute({}) == 0
    assert cronicle_shift_minute(None) == 0


def test_minute_garbage_falls_back_to_hour_start():
    """Не-цифры и вышедшие за час значения выкидываются — остаётся ноль."""
    assert cronicle_shift_minute({'minutes': ['x', 120]}) == 0
    assert cronicle_shift_minute({'minutes': ['45']}) == 45


# ————— согласованность обоих концов —————

def test_round_trip_shifts_to_timing_to_shifts():
    """Смена → перечень → смена обязана вернуть ту же ленту, что человек задал."""
    rows = [{'from': '09:00', 'to': '18:00'}, {'from': '22:00', 'to': '24:00'}]
    assert cronicle_shift_rows(cronicle_shift_timing(rows)) == rows


def test_round_trip_timing_keeps_hours_and_minute():
    """Обратный ход: перечень с минутой 15 после ленты остаётся тем же перечнем."""
    timing = {'hours': [2, 3], 'minutes': [15]}
    back = cronicle_shift_timing(cronicle_shift_rows(timing), minute=cronicle_shift_minute(timing))
    assert back == timing
