"""Тесты `journal_key`: отпечаток — одинаковой на ту же ошибку, разный на другую.

Чистая текстовая логика без внешнего мира: вычёркивание uuid, адресов и чисел,
первая строка, усечение по длине столбца.
"""
import hashlib
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from journal_.journal_key import journal_key, JOURNAL_KEY_MESSAGE_MAX

UUID_A = '3f2504e0-4f89-11d3-9a0c-0305e82c3301'
UUID_B = '2c1b3d4e-5f6a-7b8c-9d0e-1f2a3b4c5d6e'


# ————— меняющиеся куски вычёркиваются —————

def test_uuid_does_not_split_the_key():
    """Два uuid в тексте — та же ошибка: журнал сводит их в одну строку."""
    assert journal_key(message=f'сессия {UUID_A} не найдена') == \
        journal_key(message=f'сессия {UUID_B} не найдена')


def test_uppercase_uuid_is_masked_too():
    """Регистр uuid не важен: маска case-insensitive."""
    assert journal_key(message=f'session {UUID_A.upper()} gone') == \
        journal_key(message=f'session {UUID_B} gone')


def test_memory_addresses_are_masked():
    """`at 0x7f…` разводит одну ошибку по строкам — адрес обязан вычёркиваться."""
    assert journal_key(message='<Task 1> at 0x7f9c2a1b0> failed') == \
        journal_key(message='<Task 1> at 0x7faa00ff0> failed')


def test_three_digit_numbers_masked():
    """Номер задачи — id: «5219» и «5220» — одна ошибка, а не две."""
    assert journal_key(message='задача 5219 не найдена') == \
        journal_key(message='задача 5220 не найдена')


def test_two_digit_numbers_stay_distinct():
    """Два знака оставлены намеренно: «код 42» и «код 43» — разные ошибки."""
    assert journal_key(message='отказ, код 42') != \
        journal_key(message='отказ, код 43')


def test_mixed_variables_collapse_to_one_key():
    """Одна ошибка с id, адресом и длительностью — один отпечаток целиком."""
    a = journal_key(message='task 5219 at 0x7f9ab1 done in 1234 ms')
    b = journal_key(message='task 5221 at 0x7fbb00 done in 987 ms')
    assert a == b


def test_cyrillic_message_is_stable():
    """UTF-8 в текст ошибки проходит без падения и тоже чистится по правилам."""
    assert journal_key(message='задача 5219 упала: переполнение') == \
        journal_key(message='задача 5220 упала: переполнение')


# ————— форма сообщения —————

def test_only_first_line_matters():
    """Приклеенная трассировка не должна разводиться адресами: берём первую строку."""
    a = journal_key(message='задача 5219 не найдена\nTraceback...\n'
                            'File "/usr/lib/python3/site-packages/x.py", line 9, '
                            'in run at 0x7f11')
    b = journal_key(message='задача 5220 не найдена\nTraceback...\n'
                            'File "/opt/other/y.py", line 77, in go at 0x7f22')
    assert a == b


def test_message_is_stripped():
    """Хвостовые пробелы и переносы — не отличие ошибки."""
    assert journal_key(message='  boom  \n') == journal_key(message='boom')


def test_message_beyond_column_is_dropped():
    """Отпечаток считается по тому, что влезет в столбец: хвост за 2000 знаков — не отличие."""
    tail_a = 'x' * JOURNAL_KEY_MESSAGE_MAX + '_хвост_первый'
    tail_b = 'x' * JOURNAL_KEY_MESSAGE_MAX + '_хвост_второй'
    assert journal_key(message=tail_a) == journal_key(message=tail_b)
    # начало же, напротив, значимо
    assert journal_key(message=tail_a) != \
        journal_key(message='y' * JOURNAL_KEY_MESSAGE_MAX + '_хвост_первый')


# ————— parts и форма ключа —————

def test_parts_are_kept_verbatim():
    """parts — ключи, а не проза: числа в них не вычёркиваются."""
    assert journal_key('task-5219', message='boom') != \
        journal_key('task-5220', message='boom')


def test_part_order_matters():
    """Разный порядок частей — разный отпечаток: склейка идёт по месту."""
    assert journal_key('сервер', 'uvicorn', message='boom') != \
        journal_key('uvicorn', 'сервер', message='boom')


def test_empty_and_none_inputs_are_the_same_key():
    """`None` и пустота — одно: None нигде не должен дать отдельную строку."""
    assert journal_key(None, message=None) == journal_key('', message='')
    assert journal_key(message='') != journal_key('логгер', message='')


def test_key_is_deterministic_32_hex():
    """32 шестнадцатеричных знака и повторимость вызова — контракт столбца."""
    key = journal_key('job', message='boom 42')
    assert len(key) == 32 and all(one in '0123456789abcdef' for one in key)
    assert key == journal_key('job', message='boom 42')
    assert key == hashlib.md5('job|boom 42'.encode('utf-8')).hexdigest()
