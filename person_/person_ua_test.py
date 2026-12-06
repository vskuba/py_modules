"""Тесты `person_ua`: согласование рода, правило женской фамилии, повторяемость по rand — офлайн.

Случайность подменяется seeded-`random.Random` или приёмником с фиксированной фамилией:
списки справочника живые, а сеть, файлы и прочая механика модулю не нужны вовсе.
"""
import random
import re
import sys

import person_.person_ua as ua_module
from person_.person_ua import (
    PERSON_UA_FIRST_F,
    PERSON_UA_FIRST_M,
    PERSON_UA_LAST,
    person_ua_name,
    person_ua_surname_female,
)

CLI_LINE = re.compile(r'^[А-ЯІЇЄҐ][\w’\']* [А-ЯІЇЄҐ][\w’\']*  \((m|f)\)$')


# ————— согласование по роду —————

def test_male_gender_takes_male_names_and_untouched_surname():
    """Мужской род: имя из мужского списка, фамилия — как в справочнике, без изменений."""
    rand = random.Random(42)
    for _ in range(30):
        person = person_ua_name('m', rand)
        assert person['gender'] == 'm'
        assert person['first'] in PERSON_UA_FIRST_M
        assert person['last'] in PERSON_UA_LAST


def test_female_gender_takes_female_names_and_female_surname():
    """Женский род: имя из женского списка, фамилия — ровно та же, что даёт правило."""
    rand = random.Random(42)
    for _ in range(30):
        person = person_ua_name('f', rand)
        assert person['gender'] == 'f'
        assert person['first'] in PERSON_UA_FIRST_F
        # та же фамилия, пропущенная через правило ещё раз, не меняется (женская форма устойчива)
        assert person_ua_surname_female(person['last']) == person['last']


def test_female_form_applies_to_every_surname_in_reference():
    """Для каждой фамилии справочника генератор выдаёт ровно то, что правило."""
    for last in PERSON_UA_LAST:
        male = person_ua_name('m', _FixedLastRand(last))
        female = person_ua_name('f', _FixedLastRand(last))
        assert male['last'] == last
        assert female['last'] == person_ua_surname_female(last), last


def test_gender_adjective_surnames_lose_masculine_ending():
    """Родовые фамилии у женщины не могут остаться на `-ський`, `-цький`, `-ий`."""
    for last in PERSON_UA_LAST:
        if person_ua_surname_female(last) != last:      # только те, у которых есть родовая форма
            assert not person_ua_name('f', _FixedLastRand(last))['last'] \
                .endswith(('ський', 'цький', 'зький', 'ий', 'ій')), last


def test_unrecognised_gender_falls_back_to_coin():
    """Род не «m»/«f» — бросается монеткой; за 40 бросков выпадают оба."""
    rand = random.Random(42)
    seen = set()
    for _ in range(40):
        person = person_ua_name('ж', rand)
        assert person['gender'] in ('m', 'f')
        assert (person['first'] in PERSON_UA_FIRST_M) == (person['gender'] == 'm')
        seen.add(person['gender'])
    assert seen == {'m', 'f'}


def test_explicit_gender_survives_any_randomness():
    """Заданный род монеткой не перебивается: 20 бросков — и тот же пол."""
    rand = random.Random(7)
    assert {person_ua_name('f', rand)['gender'] for _ in range(20)} == {'f'}
    assert {person_ua_name('m', rand)['gender'] for _ in range(20)} == {'m'}


def test_same_seed_replays_the_same_people():
    """Два `Random(7)` дают дословно одни и те же имена — проверка разнообразия это учитывает."""
    rand = random.Random(7)
    first = [person_ua_name(rand=rand) for _ in range(10)]
    rand = random.Random(7)
    second = [person_ua_name(rand=rand) for _ in range(10)]
    assert first == second
    assert len({(p['first'], p['last']) for p in first}) > 1


def test_without_rand_returns_a_consistent_person():
    """Вызов вообще без доводов — та же инвариантность: пол, список имени, форма фамилии."""
    person = person_ua_name()
    assert person['gender'] in ('m', 'f')
    assert person['first'] in (PERSON_UA_FIRST_M if person['gender'] == 'm' else PERSON_UA_FIRST_F)
    assert person_ua_surname_female(person['last']) == person['last'] or person['gender'] == 'm'


# ————— женская форма фамилии —————

def test_adjective_surnames_take_feminine_rule():
    """Каждое длинное окончание раньше короткого `-ий`: «Левицький» → «Левицька», а не «Левицьй»."""
    for male, female in (('Левицький', 'Левицька'), ('Терлецький', 'Терлецька'),
                         ('Бондаревський', 'Бондаревська'), ('Вишневський', 'Вишневська'),
                         ('Козький', 'Козька'), ('Чорний', 'Чорна'),
                         ('Безверхій', 'Безверхя'), ('Малий', 'Мала')):
        assert person_ua_surname_female(male) == female, male


def test_indeclinable_surnames_returned_unchanged():
    """`-енко`, `-ук`, существительные по роду не меняются — это свойство языка."""
    for last in ('Шевченко', 'Ковальчук', 'Мороз', 'Гуменюк', 'Жук', 'Цимбал', 'Сорока'):
        assert person_ua_surname_female(last) == last, last


def test_surname_female_tolerates_blanks_and_spaces():
    """Пустота, None и обрамляющие пробелы не ломают правило."""
    assert person_ua_surname_female('') == ''
    assert person_ua_surname_female(None) == ''
    assert person_ua_surname_female('  Чорний  ') == 'Чорна'


# ————— справочные списки —————

def test_first_name_lists_are_disjoint_and_well_formed():
    """Имя не живёт в обоих родах сразу; каждая запись — «большая буква + строчные»."""
    assert len(set(PERSON_UA_FIRST_M)) == len(PERSON_UA_FIRST_M)
    assert len(set(PERSON_UA_FIRST_F)) == len(PERSON_UA_FIRST_F)
    assert not set(PERSON_UA_FIRST_M) & set(PERSON_UA_FIRST_F)
    for name in PERSON_UA_FIRST_M + PERSON_UA_FIRST_F + PERSON_UA_LAST:
        assert name == name.strip() and name[0].isupper() and name[1:].islower(), name


def test_last_names_are_stored_masculine():
    """Справочник хранит мужскую форму: женских окончаний в нём быть не может."""
    assert len(set(PERSON_UA_LAST)) == len(PERSON_UA_LAST)
    assert not [last for last in PERSON_UA_LAST if last.endswith(('ська', 'цька', 'зька'))]


# ————— CLI —————

def test_cli_prints_requested_count_of_names(monkeypatch, capsys):
    """CLI: `count` строк вида «Ім'я Прізвище  (m|f)», код возврата 0."""
    monkeypatch.setattr(sys, 'argv', ['person_.person_ua', '5'])
    assert ua_module._main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5
    for line in lines:
        assert CLI_LINE.match(line), line


def test_cli_zero_count_still_prints_one_name(monkeypatch, capsys):
    """`max(1, count)`: ноль — одна строка, а не пустой вывод."""
    monkeypatch.setattr(sys, 'argv', ['person_.person_ua', '0'])
    ua_module._main()
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_cli_gender_flag_and_seed_replay(monkeypatch, capsys):
    """`--gender f --seed …`: только женские строки, и тот же seed — тот же вывод."""
    monkeypatch.setattr(sys, 'argv', ['person_.person_ua', '4', '--gender', 'f', '--seed', '123'])
    ua_module._main()
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4
    for line in lines:
        assert line.endswith('  (f)'), line
        surname = line.split()[1]
        assert not surname.endswith(('ський', 'цький', 'зький', 'ий', 'ій')), surname
    ua_module._main()
    assert capsys.readouterr().out.splitlines() == lines


# ————— подставные —————


class _FixedLastRand:
    """Случайность с подменой: фамилия — заданная, остальное — первый элемент списка."""

    def __init__(self, last):
        self.last = last

    def choice(self, seq):
        return self.last if seq is PERSON_UA_LAST else seq[0]
