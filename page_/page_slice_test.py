"""Тесты `page_slice` / `page_count` / `page_answer`: арифметика страниц на всех краях.

Модуль чистая арифметика — мока нет ни на что, только входы из адресной строки
(`abc`, пустое, `1.5`, ноль, отрицательное, `100000`) и пустой список.
"""
from page_.page_slice import (PAGE_SLICE_PER_PAGE, PAGE_SLICE_PER_PAGE_MAX,
                              page_answer, page_count, page_slice)

# ————— page_slice: границы страницы —————


def test_page_slice_computes_offset_and_limit_for_middle_page():
    """Середина списка: смещение `(page-1)*per_page`, предел — сам `per_page`."""
    bounds = page_slice(page=3, per_page=10, total=100)
    assert bounds == {'page': 3, 'per_page': 10, 'pages': 10,
                      'offset': 20, 'limit': 10}


def test_page_slice_defaults_to_first_page_of_fifty():
    """Вызов без аргументов — первая страница по полсотни, `pages` не известен."""
    bounds = page_slice()
    assert bounds['page'] == 1 and bounds['per_page'] == PAGE_SLICE_PER_PAGE == 50
    assert bounds['offset'] == 0 and bounds['limit'] == 50 and bounds['pages'] == 0


def test_page_slice_falls_back_to_first_page_on_garbage():
    """`?page=abc`, пустое, `None`, ноль, минус — всё это первая страница, не ошибка."""
    for bad in ('abc', '', None, 0, -7, '   '):
        assert page_slice(page=bad)['page'] == 1, bad
        assert page_slice(page=bad)['offset'] == 0, bad


def test_page_slice_accepts_query_string_numbers():
    """Номер из адресной строки — строка; `int()` от неё честный, дробь режется вниз."""
    assert page_slice(page='2', per_page=10, total=100)['offset'] == 10
    assert page_slice(page=1.9, per_page=10)['page'] == 1


def test_page_slice_garbage_per_page_uses_default():
    """`?per_page=abc` или `1.5` — умолчание, а не падение и не единица."""
    for bad in ('abc', '1.5', None, ''):
        assert page_slice(per_page=bad)['per_page'] == PAGE_SLICE_PER_PAGE, bad


def test_page_slice_per_page_never_below_one():
    """`?per_page=0` и минус — по одной строке, запрос `LIMIT 0` не уезжает наружу."""
    for bad in (0, -10):
        bounds = page_slice(page=1, per_page=bad, total=5)
        assert bounds['per_page'] == 1 and bounds['limit'] == 1, bad


def test_page_slice_per_page_capped_at_max():
    """`?per_page=100000` подрезается потолком: браузер не рисует секунду."""
    bounds = page_slice(page=2, per_page=100000, total=10000)
    assert bounds['per_page'] == PAGE_SLICE_PER_PAGE_MAX == 500
    assert bounds['offset'] == 500


# ————— края номера страницы и `total` —————


def test_page_number_trimmed_to_last_existing_page():
    """Номер больше, чем страниц, — подрезается последним, а не отказом."""
    bounds = page_slice(page=99, per_page=10, total=100)
    assert bounds['page'] == 10 and bounds['pages'] == 10 and bounds['offset'] == 90


def test_page_not_trimmed_when_total_unknown():
    """Без `total` резать нечем: номер остаётся как есть, `pages` — ноль («не знаем»)."""
    bounds = page_slice(page=99, per_page=10, total=None)
    assert bounds['pages'] == 0 and bounds['page'] == 99 and bounds['offset'] == 980


def test_empty_list_has_one_page_not_zero():
    """Пустой список — одна пустая страница, и любая просьба режется в неё."""
    assert page_count(0) == 1
    bounds = page_slice(page=5, per_page=10, total=0)
    assert bounds == {'page': 1, 'per_page': 10, 'pages': 1, 'offset': 0, 'limit': 10}


def test_page_count_rounds_up_with_exact_integers():
    """Деление вверх целыми: ровный остаток — без лишней, микрон — ровно та граница."""
    assert page_count(100, 10) == 10
    assert page_count(101, 10) == 11
    assert page_count(99, 10) == 10
    # ровно на единицу больше целого числа страниц float-арифметикой бы терялась;
    # `-(-a // b)` считает точно и на списках в квинтиллион строк.
    assert page_count(10 ** 18 + 1, 1) == 10 ** 18 + 1


def test_page_count_garbage_inputs_stay_positive():
    """Отрицательный и мусорный `total` — одна страница; нулевой `per_page` — по одной."""
    assert page_count(-5) == 1
    assert page_count(None) == 1
    assert page_count('abc') == 1
    assert page_count(10, 0) == 10  # per_page floor = 1
    assert page_count(10, 'abc') == 1  # мусорный per_page — умолчание 50


# ————— page_answer: конверт для общего пейджера —————


def test_page_answer_envelope_shape_and_shown_real_len():
    """Форма конверта — та, что ждёт `pager.js`; `shown` — реальный хвост страницы."""
    env = page_answer(rows=[1, 2, 3, 4, 5, 6, 7], total=137, page=3, per_page=50)
    assert set(env) >= {'rows', 'total', 'page', 'pages', 'per_page', 'shown'}
    assert env['shown'] == 7 and env['pages'] == 3 and env['page'] == 3
    assert env['rows'] == [1, 2, 3, 4, 5, 6, 7] and env['total'] == 137


def test_page_answer_clamps_page_and_counts_pages():
    """Просьба за краем: в конверте подрезанный номер и честное `pages`."""
    env = page_answer(rows=[], total=95, page=99, per_page=10)
    assert env['page'] == 10 and env['pages'] == 10 and env['shown'] == 0


def test_page_answer_extra_keys_merge_in():
    """`**extra` доезжает до клиента рядом с полями пейджера."""
    env = page_answer(rows=[1], total=1, live=9, filter='active')
    assert env['live'] == 9 and env['filter'] == 'active'


def test_page_answer_edge_inputs_do_not_crash():
    """Строк нет, `total` минус, страница `abc` — пустой ответ первой страницы."""
    env = page_answer(rows=None, total=-5, page='x')
    assert env['rows'] == [] and env['shown'] == 0 and env['total'] == 0
    assert env['page'] == 1 and env['pages'] == 1
