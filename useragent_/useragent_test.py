"""Тесты справочника `useragent_`: профили, доли, согласованные заголовки — офлайн.

Модуль — чистые данные и функции без ввода-вывода: ничего не мокий, всё проверяется
напрямую. Отдельные тесты держат инварианты справочника (версия подсказок ↔ версия
в строке, доли, запрет `Accept-Encoding`) — они обязаны осыпаться, если список
поправят только наполовину.
"""
import random
import re

from useragent_.useragent_ import (
    USERAGENT_COMMON_HEADERS, USERAGENT_PROFILES,
    useragent_find, useragent_headers, useragent_list, useragent_pick,
)

FIELDS = {'code', 'title', 'user_agent', 'platform', 'sec_ch_ua', 'mobile',
          'language', 'weight'}


# ————— выдача профилей —————

def test_list_returns_copies_not_the_reference():
    """Зовущий правит выдачу под себя — справочник для всего процесса не меняется."""
    rows = useragent_list()
    assert len(rows) == len(USERAGENT_PROFILES)

    rows[0]['user_agent'] = 'подделка'
    assert USERAGENT_PROFILES[0]['user_agent'] != 'подделка'


def test_find_returns_copy_of_the_profile():
    """`find` отдаёт копию: правка ответа не просочится в справочник."""
    got = useragent_find('chrome-win')
    assert got['user_agent']
    got['weight'] = -1
    assert useragent_find('chrome-win')['weight'] > 0


def test_find_unknown_code_or_none_gives_empty():
    """Код из базы мог остаться от убранного профиля — это пустой словарь, не отказ."""
    assert useragent_find('ie-6-on-winxp') == {}
    assert useragent_find(None) == {}
    assert useragent_find('') == {}


# ————— выбор по долям —————

def test_pick_restricted_to_given_codes():
    """`codes` сужает пул: за перечисленное выбор не выходит ни при каком зерне."""
    allowed = {'safari-iphone', 'safari-mac'}
    for seed in range(30):
        got = useragent_pick(codes=allowed, rand=random.Random(seed))
        assert got['code'] in allowed, seed


def test_pick_with_unknown_codes_only_gives_empty():
    """Ни один код не опознан — пул пуст, ответ пустой, а не падение."""
    assert useragent_pick(codes=('ghost',)) == {}


def test_pick_same_seed_gives_same_profile():
    """Зерно решает всё: повторив зерно, повторяешь и выбор."""
    assert useragent_pick(rand=random.Random(9)) == useragent_pick(rand=random.Random(9))


def test_pick_distribution_follows_weights():
    """Доли, а не поровну: частый профиль берётся заметно чаще редкого, но редкий не исчезает."""
    rand = random.Random(42)  # один генератор на всю выборку, не новый зерно на итерацию
    picks = [useragent_pick(rand=rand)['code'] for _ in range(30000)]

    def share(code):
        return picks.count(code) / len(picks)

    assert share('chrome-win') > 0.25        # вес 34
    assert share('chrome-android') > 0.18    # вес 26
    assert 0 < share('firefox-win') < 0.08   # вес 4: редкость, но водится


# ————— заголовки —————

def test_headers_chrome_gets_full_consistent_set():
    """Chromium: общие заголовки + строка + язык + все три клиентские подсказки."""
    headers = useragent_headers(useragent_find('chrome-win'))

    assert set(USERAGENT_COMMON_HEADERS) <= set(headers)
    assert headers['User-Agent'] == useragent_find('chrome-win')['user_agent']
    assert headers['Accept-Language'].startswith('uk-UA')
    assert headers['Sec-CH-UA'] == useragent_find('chrome-win')['sec_ch_ua']
    assert headers['Sec-CH-UA-Mobile'] == '?0'
    assert headers['Sec-CH-UA-Platform'] == '"Windows"'


def test_headers_mobile_flag_tracks_the_profile():
    """`Sec-CH-UA-Mobile` — про мобильность профиля, а не про строку."""
    assert useragent_headers(useragent_find('chrome-android'))['Sec-CH-UA-Mobile'] == '?1'
    assert useragent_headers(useragent_find('edge-win'))['Sec-CH-UA-Mobile'] == '?0'


def test_headers_safari_and_firefox_never_get_client_hints():
    """Подсказки шлёт только Chromium: приписать их Safari — выдать себя."""
    for code in ('safari-iphone', 'safari-mac', 'firefox-win'):
        headers = useragent_headers(useragent_find(code))
        assert not [k for k in headers if k.startswith('Sec-CH-UA')], code
        assert headers['User-Agent'], code


def test_headers_empty_profile_gives_empty_headers():
    """«Не знаем, кем представиться» честнее представления наугад."""
    assert useragent_headers({}) == {}
    assert useragent_headers({'code': 'broken', 'user_agent': ''}) == {}


def test_headers_profile_without_language_falls_back_to_en():
    """Языка в профиле нет — дефолт браузера, а не ключ с пустым значением."""
    headers = useragent_headers({'user_agent': 'Mozilla/5.0 (Test)'})
    assert headers['Accept-Language'] == 'en-US,en;q=0.9'


def test_headers_with_referer_marks_same_origin():
    """Переход по ссылке — не прямой заход: `Referer` есть, `Sec-Fetch-Site` уже не `none`."""
    plain = useragent_headers(useragent_find('chrome-win'))
    assert plain['Sec-Fetch-Site'] == 'none'
    assert 'Referer' not in plain

    ref = useragent_headers(useragent_find('chrome-win'), referer='https://shop.example/cart')
    assert ref['Referer'] == 'https://shop.example/cart'
    assert ref['Sec-Fetch-Site'] == 'same-origin'


def test_headers_never_advertise_accept_encoding():
    """`Accept-Encoding` нет намеренно: сервер пришлёт тело, которое клиент не развернёт."""
    for row in useragent_list():
        headers = useragent_headers(row)
        assert 'Accept-Encoding' not in headers, row['code']


def test_headers_caller_edits_do_not_touch_common_set():
    """Выдача — копия: правка заголовков заказа не портит набор для соседних заказов."""
    headers = useragent_headers(useragent_find('chrome-win'))
    headers['Accept'] = 'text/plain'
    assert USERAGENT_COMMON_HEADERS['Accept'].startswith('text/html')


# ————— целость справочника —————

def test_profiles_have_unique_codes_and_all_fields():
    """Состав справочника: коды не повторяются, поля на месте, доли живые."""
    codes = [row['code'] for row in USERAGENT_PROFILES]
    assert len(codes) == len(set(codes))
    for row in USERAGENT_PROFILES:
        assert set(row) == FIELDS, row['code']
        assert isinstance(row['mobile'], bool) and row['weight'] > 0, row['code']


def test_profiles_client_hints_version_matches_ua_version():
    """Инвариант шапки: `Sec-CH-UA` обязан совпадать с версией Chrome в строке.

    Chrome шлёт и то, и другое; несовпадение сайт-антибот видит мгновенно, поэтому
    правка списка наполовину (версию в строке обновили, подсказки забыли) обязана
    ронять этот тест.
    """
    for row in USERAGENT_PROFILES:
        found = re.search(r'Chrome/(\d+)', row['user_agent'])
        if not found:
            # Safari и Firefox: в строке нет `Chrome/` — значит и подсказок нет вовсе.
            assert not row['sec_ch_ua'], row['code']
            continue
        ua_major = int(found.group(1))
        hint_major = int(re.search(r'"Chromium";v="(\d+)"', row['sec_ch_ua']).group(1))
        assert hint_major == ua_major, row['code']

        brand = 'Microsoft Edge' if row['code'] == 'edge-win' else 'Google Chrome'
        assert f'"{brand}";v="{ua_major}"' in row['sec_ch_ua'], row['code']
        if row['code'] == 'edge-win':
            assert f'Edg/{ua_major}.0.0.0' in row['user_agent']
