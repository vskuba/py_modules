"""Тесты `email_.email_`: имя → адрес — офлайн, на seed'ованном случайнике.

Почты и сети здесь нет: формы имени, хвосты, веса доменов — чистая логика.
Случайность передаём доводом (`rand=Random(seed)`) — ответы повторяемы, а
вывод не зависит от того, что скажет глобальный `random`.
"""
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

import email_.email_ as mod
from email_.email_ import (EMAIL_TAILS, EMAIL_TAILS_FORCED, EMAIL_YEAR_FROM,
                           EMAIL_YEAR_TO, email_latin, email_local, email_make)

REPO = Path(__file__).resolve().parents[1]

# Хвост: один разделитель (чаще всего пустой) и до четырёх цифр — год длиннее всего.
TAIL = r'(?:[._-]?\d{1,4})?'


# ————— транслитерация имени —————

def test_latin_keeps_letters_and_drops_the_rest():
    """Нижний регистр, латиница; пробелы, скобки и цифры из поля «имя» — вон."""
    assert email_latin('Anna 95 :)') == 'anna'
    assert email_latin('anna95') == 'anna'      # цифры — не часть имени, а хвост чужого ника
    assert email_latin('VASYL') == 'vasyl'
    assert email_latin('') == '' and email_latin(None) == '' and email_latin(2007) == ''


def test_cyrillic_goes_through_common_table():
    """Кириллица — транслитом общего слоя, буква в букву (таблица `i18n_translit_cyr`)."""
    assert email_latin('Василь') == 'vasil'     # ь отбрасывается
    assert email_latin('Пупкин') == 'pupkin'
    assert email_latin('Юрій') == 'yuriy'       # украинские і/й
    assert email_latin('Хвиля') == 'khvilya'
    assert email_latin('Щука') == 'shchuka'
    assert email_latin('Ёлка') == 'yolka'       # русские ё


# ————— левая часть адреса —————

def test_local_shape_stays_a_clean_address():
    """Любая форма: только `[a-z0-9._-]`, без пустого адреса, без двух разделителей подряд."""
    for seed in range(150):
        local = email_local('vasyl', 'lapko', random.Random(seed))
        assert local and local == local.lower()
        assert re.fullmatch(r'[a-z0-9]([a-z0-9._-]*[a-z0-9])?', local), local
        assert not re.search(r'[._-]{2}', local), local            # `v..lapko` не встречается у людей
        assert len(local) <= mod.EMAIL_LOCAL_MAX, local


def test_all_declared_shapes_show_up_and_only_them():
    """За 200 бросков формы покрываются почти все, и ни одна не сворачивает за список."""
    families = _families('vasyl', 'lapko')
    seen = _seen_families((email_local('vasyl', 'lapko', random.Random(seed))
                           for seed in range(200)), families)
    assert len(seen) >= 8, seen   # веса таковы, что за 200 бросков не выпасть бы двум-трём


def test_bare_first_name_always_gets_a_tail():
    """⚠ Голое имя без различителя — не адрес, а чужой ящик: хвост обязателен всегда."""
    for seed in range(200):
        local = email_local('sergey', '', random.Random(seed))
        assert local != 'sergey', seed
        assert re.fullmatch(r'sergey[._-]?\d{1,4}', local), local


def test_bare_shape_from_the_full_list_gets_a_tail_too():
    """Форма `first` из полного списка — тот же случай: признак «совпало с именем», не дорога."""
    for seed in range(200):
        assert email_local('vasyl', 'lapko', random.Random(seed)) != 'vasyl', seed


def test_local_is_truncated_at_the_cap():
    """Имя длиннее потолка режется по `EMAIL_LOCAL_MAX` — и без разделителя на конце."""
    for seed in range(20):
        assert email_local('a' * 40, '', random.Random(seed)) == 'a' * 30


def test_empty_names_give_empty_local():
    assert email_local('', '') == ''
    assert email_local(email_latin('🔥'), email_latin('💧')) == ''


def test_shape_apply_maps_every_declared_shape():
    """Каждая форма из `EMAIL_SHAPES` собирается по своему шаблону; незнакомая — голое имя."""
    got = {shape: mod._shape_apply(shape, 'vasyl', 'lapko') for shape, _ in mod.EMAIL_SHAPES}
    assert got == {
        'first': 'vasyl', 'first.last': 'vasyl.lapko', 'firstlast': 'vasyllapko',
        'first_last': 'vasyl_lapko', 'flast': 'vlapko', 'f.last': 'v.lapko',
        'last.first': 'lapko.vasyl', 'lastfirst': 'lapkovasyl', 'first-last': 'vasyl-lapko',
        'first.l': 'vasyl.l', 'lastf': 'lapkov',
    }
    assert mod._shape_apply('who-knows', 'vasyl', 'lapko') == 'vasyl'


def test_forced_tails_drop_only_the_empty_variant():
    """Таблица «хвост обязателен» выводится из основной — веса не разъезжаются."""
    assert tuple(k for k, _ in EMAIL_TAILS_FORCED) == tuple(k for k, _ in EMAIL_TAILS if k)


# ————— цифровые хвосты —————

def test_tail_kinds_stay_in_declared_bands():
    """Год — из взрослых лет, `year2` — всегда ровно две цифры (с ведущим нулём), остальное по диапазону."""
    for seed in range(60):
        dice = random.Random(seed)
        assert EMAIL_YEAR_FROM <= int(mod._tail_make('year', dice)) <= EMAIL_YEAR_TO
        assert re.fullmatch(r'\d{2}', mod._tail_make('year2', dice))
        assert 1 <= int(mod._tail_make('digits', dice)) <= 999
        assert 1 <= int(mod._tail_make('number', dice)) <= 9
        assert mod._tail_make('', dice) == ''


def test_year_two_keeps_the_leading_zero():
    """2000 → `00`, а не `0`: по два знака — и для ведёрка `ivan00@`."""
    assert mod._tail_make('year2', _Fixed(2000)) == '00'
    assert mod._tail_make('year', _Fixed(2000)) == '2000'


# ————— адрес целиком —————

def test_make_composes_local_and_domain():
    """Справа — домен из выданных, слева — форма из списка; ничего постороннего."""
    fam = _families('ivan', 'petrov')
    pattern = '|'.join(f'(?:{p}@gmail\\.com|{p}@ukr\\.net)' for p in fam.values())
    for seed in range(60):
        address = email_make('ivan', 'petrov', {'gmail.com': 2, 'ukr.net': 1},
                             [], random.Random(seed))
        assert re.fullmatch(pattern, address), address


def test_make_without_domains_is_empty():
    """Домены не выдумываем: пусто на входе — пусто на выходе."""
    assert email_make('ivan', 'petrov', [], rand=random.Random(1)) == ''
    assert email_make('ivan', 'petrov', {'': 3}, rand=random.Random(1)) == ''


def test_make_with_untransliterable_name_is_empty():
    """Из имени без единой латинской буквы адреса не выходит — и это ответ, а не отказ."""
    assert email_make('🔥💧', '', ['gmail.com'], rand=random.Random(3)) == ''


def test_make_is_repeatable_with_a_seed():
    """Тот же seed — тот же набор; разные seeds — не один и тот же адрес на всех."""
    one = [email_make('иван', 'петров', {'gmail.com': 2, 'ukr.net': 1},
                      [], random.Random(7)) for _ in range(4)]
    assert one[0] == one[1] == one[2] == one[3]
    spread = {email_make('иван', 'петров', ['gmail.com', 'ukr.net'], [], random.Random(s))
              for s in range(40)}
    assert len(spread) >= 2


def test_domain_weights_shift_the_share():
    """Словарь `{домен: вес}` — доля в выдаче; список — поровну (см. `email_make`)."""
    counts = {'bulk.com': 0, 'rare.com': 0}
    for seed in range(400):
        _, _, domain = email_make('bob', 'ross', {'bulk.com': 19, 'rare.com': 1},
                                 [], random.Random(seed)).partition('@')
        counts[domain] += 1
    assert counts['bulk.com'] >= counts['rare.com'] * 5 and counts['rare.com'] >= 1


def test_domains_weighted_normalizes_input():
    """Пустые имена доменов вон, вес не меньше единицы; список — все с весом 1."""
    assert mod._domains_weighted({'': 5, 'a.com': 0}) == (('a.com', 1),)
    assert mod._domains_weighted(['x.com', '']) == (('x.com', 1),)
    assert mod._domains_weighted({}) == () and mod._domains_weighted([]) == ()


def test_cyrillic_input_arrives_transliterated():
    """«Вася Пупкин» — адрес из форм `vasya`/`pupkin`, не из исходных букв."""
    fam = _families('vasya', 'pupkin')
    _seen_families((email_make('Вася', 'Пупкин', ['gmail.com'], [], random.Random(seed))
                    .partition('@')[0] for seed in range(120)), fam)


def test_taken_address_is_retried_until_free(monkeypatch):
    """Занятое совпадение — попытка заново; дошедший до свободного адрес отдаётся."""
    gives = iter(['dup', 'dup', 'fresh'])
    monkeypatch.setattr(mod, 'email_local', lambda first, last, rand=None: next(gives))

    assert email_make('ivan', 'petrov', ['x.com'], {'dup@x.com'}, random.Random(0)) == 'fresh@x.com'


def test_taken_exhaustion_returns_the_last_try(monkeypatch):
    """Десять попыток — и адрес отдаётся как есть: пустой строкой имени не платят."""
    calls = []

    def always(first, last, rand=None):
        calls.append(first)
        return 'same'

    monkeypatch.setattr(mod, 'email_local', always)

    assert email_make('ivan', 'petrov', ['x.com'], {'same@x.com'}, random.Random(0)) == 'same@x.com'
    assert len(calls) == 10   # ровно заявленный потолок попыток


@pytest.mark.xfail(strict=True, reason='BUG: форма `first` не выбрасывается при пустом имени — '
                                       'локальная часть выходит пустой, и `email_make` '
                                       'возвращает "" вместо форм от фамилии')
def test_surname_alone_should_still_build_an_address():
    """Имя — мусор, фамилия даёт буквы: пустая строка против договора («нет ни одной
    латинской буквы» — из фамилии они вышли). На части seed'ов форма `first` по пустому
    имени даёт пустую локальную часть, и `email_make` выходит с "" без повторов."""
    made = [email_make('2007', 'Ivanov', ['gmail.com'], [], random.Random(seed))
            for seed in range(60)]
    assert all(made), [s for s, m in enumerate(made) if not m]


# ————— CLI —————

def test_cli_with_seed_repeats_the_same_batch():
    """`--seed` обещает повторяемый ответ: вывод CLI совпадает с тем же прогоном в процессе."""
    proc = subprocess.run(
        [sys.executable, '-m', 'email_.email_', 'Вася', 'Пупкин',
         '--domains', 'gmail.com', '-n', '3', '--seed', '5'],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr

    dice, expected = random.Random(5), []
    for _ in range(3):
        expected.append(email_make('Вася', 'Пупкин', {'gmail.com': 1}, expected, dice))
    assert proc.stdout.strip().splitlines() == expected


# ————— подставные —————

def _families(first: str, last: str) -> dict:
    """Узнаватель формы локальной части: регулярка на каждую форму из `EMAIL_SHAPES`."""
    f, l = re.escape(first), re.escape(last)
    return {
        'first': fr'{f}{TAIL}',
        'first.last': fr'{f}\.{l}{TAIL}',
        'firstlast': fr'{f}{l}{TAIL}',
        'first_last': fr'{f}_{l}{TAIL}',
        'first-last': fr'{f}-{l}{TAIL}',
        'flast': fr'{f[:1]}{l}{TAIL}',
        'f.last': fr'{f[:1]}\.{l}{TAIL}',
        'first.l': fr'{f}\.{l[:1]}{TAIL}',
        'lastf': fr'{l}{f[:1]}{TAIL}',
        'last.first': fr'{l}\.{f}{TAIL}',
        'lastfirst': fr'{l}{f}{TAIL}',
    }


def _seen_families(locals_, families: dict) -> set:
    """Каждая локальная часть обязана узнаваться хотя бы в одной форме; возвращает множество форм."""
    seen = set()
    for local in locals_:
        hit = {name for name, pattern in families.items() if re.fullmatch(pattern, local)}
        assert hit, f'не похоже ни на одну объявленную форму: {local!r}'
        seen |= hit

    return seen


class _Fixed:
    """Случайность, всегда отвечающая одно и то же число — для проверки формата хвоста."""

    def __init__(self, value: int):
        self.value = value

    def randint(self, low: int, high: int) -> int:
        return self.value
