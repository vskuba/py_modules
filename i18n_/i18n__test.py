"""`i18n__test`: резолвер переводов, список языков и две транслитерации — чистая логика, офлайн.

Ни сети, ни устройств: таблицы КМУ № 55 и «на всю кириллицу» проверяются живыми
примерами из самого закона и золотыми строками алфавитов (стабильность — контракт
`i18n_translit_cyr`), JSON-словари переводов — текстовыми значениями из БД.
"""
import runpy
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import i18n_` спотыкается
# о соседний `i18n_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import i18n_.i18n_ as mod
from i18n_.i18n_ import i18n_languages_parse, i18n_text_resolve, i18n_translit, i18n_translit_cyr


# ————— резолвер мултиязычных значений —————

def test_resolve_plain_values_pass_through():
    """Не-строка и строка без JSON — значение как есть, транслитерации не тут."""
    for value in (None, 5, ['a'], {'en': 'x'}):
        assert i18n_text_resolve(value, 'ru') is value
    for text in ('Привет', 'plain {braces} text', 'a {"ru": "x"} b', '{broken json}'):
        assert i18n_text_resolve(text, 'ru') == text


def test_resolve_picks_requested_language():
    """JSON-словарь переводов — перевод запрошенного языка, а не вся строка."""
    value = '{"ru": "Привет", "en": "Hello", "tr": "Merhaba"}'
    assert i18n_text_resolve(value, 'en') == 'Hello'
    assert i18n_text_resolve(value, 'tr') == 'Merhaba'


def test_resolve_missing_language_takes_first():
    """Языка нет в словаре — fallback первый язык вставки, а не пустая строка."""
    value = '{"ru": "Привет", "en": "Hello"}'
    assert i18n_text_resolve(value, 'de') == 'Привет'
    assert i18n_text_resolve(value, None) == 'Привет'


def test_resolve_tolerates_surrounding_whitespace():
    """Значение из БД может быть с переносами — распознавание по скобкам после strip."""
    assert i18n_text_resolve(' {"ru": "а", "en": "b"} \n', 'en') == 'b'


@pytest.mark.parametrize('text', [
    '[1,2]',            # JSON, но не словарь
    '{}',               # пустой словарь — не перевод
    '{"user_id": 5}',   # фильтр-значение: ключ не код языка
    '{"a": 1}',         # и подавно: однобуквенный ключ
])
def test_resolve_json_that_is_not_translation_returned_as_is(text):
    """Обычные JSON-значения под «словарь переводов» не подпадают — строка целиком."""
    assert i18n_text_resolve(text, 'ru') == text


def test_resolve_region_codes_count_as_languages():
    """`uk-UA` — код языка с регионом: и как ключ, и как запрошенный язык."""
    value = '{"uk-UA": "x", "ru": "y"}'
    assert i18n_text_resolve(value, 'uk-UA') == 'x'
    assert i18n_text_resolve(value, 'en') == 'x'  # miss — fallback первый


def test_resolve_non_string_translation_returned():
    """Резолвится значение любого JSON-типа, не только строка."""
    assert i18n_text_resolve('{"ru": 5}', 'ru') == 5


def test_resolve_two_letter_filter_key_swallowed():
    """Торговля эвристики: любой двубуквенный строчный ключ — «код языка», `id` тоже.

    Не бага, а цена правила «все ключи — коды языков»: фильтр `{"id": 5}` в
    текстовом значении неотличим от словаря переводов. Фиксируем как есть.
    """
    assert i18n_text_resolve('{"id": 5}', 'ru') == 5


# ————— список языков —————

def test_languages_split_strip_lowercase():
    """`'ru,EN '` → `['ru', 'en']`; порядок сохраняется, дубликаты тоже."""
    assert i18n_languages_parse('ru,EN ') == ['ru', 'en']
    assert i18n_languages_parse('uk, en, ru') == ['uk', 'en', 'ru']
    assert i18n_languages_parse('ru,ru') == ['ru', 'ru']


@pytest.mark.parametrize('languages', ['', ' , ', None, '  '])
def test_languages_empty_falls_to_russian(languages):
    """Пусто — `['ru']`: резолвер обязан получить хотя бы один язык."""
    assert i18n_languages_parse(languages) == ['ru']


# ————— транслитерация КМУ № 55 —————

@pytest.mark.parametrize('cyrl,latin', [
    ('Єнакієве', 'Yenakiieve'),      # живые примеры постановления КМУ № 55
    ('Гаєвич', 'Haievych'),
    ('Кадиївка', 'Kadyivka'),
    ('Знам\'янка', 'Znamianka'),
    ('Гетьман Сагайдачний', 'Hetman Sahaidachnyi'),
    ('Київ', 'Kyiv'),
])
def test_translit_kmu55_official_examples(cyrl, latin):
    """Буква в букву по таблице закона: диграфы, два облика, сброшенный знак."""
    assert i18n_translit(cyrl) == latin


@pytest.mark.parametrize('cyrl,latin', [
    ('Ялта', 'Yalta'),               # начальный облик — только в начале слова
    ('Йога', 'Yoha'),
    ('Їжа', 'Yizha'),
    ('Єдність', 'Yednist'),          # ь после диграфа? просто сброшен
    ('Південно-Європейський', 'Pivdenno-Yevropeiskyi'),   # дефис начинает слово
    ('ю я', 'yu ya'),                # пробел — тоже граница, строчные не титулуются
    ('1ю', '1yu'),                   # цифра — граница, а не буква
])
def test_translit_initial_form_only_at_word_start(cyrl, latin):
    """Є/Ї/Й/Ю/Я → Ye/Yi/Y/Yu/Ya в начале слова и после разделителей."""
    assert i18n_translit(cyrl) == latin


@pytest.mark.parametrize('cyrl,latin', [
    ('Знання', 'Znannia'),           # я после согласной — ia
    ('Хвиля', 'Khvylia'),
    ('з\'єднання', 'ziednannia'),    # апостроф слова не рвёт: є остаётся в joined
    ('Об\'єднання', 'Obiednannia'),
    ('Юрій', 'Yurii'),               # й в слове — i, не y
])
def test_translit_joined_form_inside_word(cyrl, latin):
    """Внутри слова те же буквы → ie/i/i/iu/ia, независимо от предшественника."""
    assert i18n_translit(cyrl) == latin


@pytest.mark.parametrize('apostrophe', ['\'', '’', 'ʼ'])
def test_translit_apostrophe_dropped_without_splitting_word(apostrophe):
    """Три вида апострофа: буква после него — не в начале слова (Знам'янка)."""
    assert i18n_translit(f'Знам{apostrophe}янка') == 'Znamianka'


def test_translit_soft_sign_dropped():
    """М'який знак латиницей не отбрасывается и слово не разрывает."""
    assert i18n_translit('Гетьман') == 'Hetman'
    assert i18n_translit('ь') == ''


def test_translit_digraph_capitals_and_mirror():
    """Диграфы с первой заглавной; регистр сохраняется; не-кириллица — зеркало."""
    assert i18n_translit('Херсон') == 'Kherson'
    assert i18n_translit('Щорс') == 'Shchors'
    assert i18n_translit('Житло') == 'Zhytlo'
    assert i18n_translit('Ґудзик') == 'Gudzyk'   # ґ — g, не h
    assert i18n_translit('МІСТО') == 'MISTO'
    assert i18n_translit('Lviv-123!') == 'Lviv-123!'
    assert i18n_translit('Ы') == 'Ы'              # русских таблица КМУ не покрывает
    assert i18n_translit('') == ''


def test_translit_word_boundaries():
    """Точка и дефис начинают новое слово: после них — начальный облик."""
    assert i18n_translit('м.Юрій') == 'm.Yurii'
    assert i18n_translit('А-Ю') == 'A-Yu'


@pytest.mark.xfail(strict=True, reason='BUG: в ALL CAPS диграфы ломают регистр — '
                                       'form[:1].upper() титулует только первую букву, '
                                       'ожидаем SHEVCHENKO/ZHYTO')
@pytest.mark.parametrize('cyrl,latin', [('ШЕВЧЕНКО', 'SHEVCHENKO'), ('ЖИТО', 'ZHYTO')])
def test_translit_all_caps_keeps_uppercase(cyrl, latin):
    """Docstring обещает «верхний регистр сохраняется» — на диграфах он не держится."""
    assert i18n_translit(cyrl) == latin


# ————— транслитерация на всю кириллицу —————

def test_cyr_documented_examples_differ_from_kmu():
    """Позиционно-независимая таблица: Юрій→Yuriy, Znannya, Khvilya — не как в КМУ."""
    assert i18n_translit_cyr('Юрій') == 'Yuriy'
    assert i18n_translit_cyr('Знання') == 'Znannya'
    assert i18n_translit_cyr('Хвиля') == 'Khvilya'
    assert i18n_translit_cyr('Гетьман Сагайдачний') == 'Getman Sagaydachniy'


def test_cyr_russian_letters_and_dropped_signs():
    """Покрывает и русские буквы: ё/ы/э/ъ/ь; ъ и ь выпадают вовсе."""
    assert i18n_translit_cyr('Ёлка') == 'Yolka'
    assert i18n_translit_cyr('объём') == 'obyom'
    assert i18n_translit_cyr('сыграть') == 'sygrat'
    assert i18n_translit_cyr('Эхо') == 'Ekho'   # посимвольная: Э→E + х→k, не англ. Echo
    assert i18n_translit_cyr('ы') == 'y'


def test_cyr_uppercase_digraphs_are_table_cells():
    """Верхний диграф — ячейка таблицы, а не capitalize(): стабильность id'ешников."""
    assert i18n_translit_cyr('Щ') == 'Shch'
    assert i18n_translit_cyr('Щука') == 'Shchuka'
    assert i18n_translit_cyr('ОБЪЁМ') == 'OBYoM'   # пропись посимвольно, не Title Case


def test_cyr_alphabets_golden():
    """Контракт «не должна меняться»: золотые строки обоих алфавитов."""
    assert i18n_translit_cyr('абвгдеёжзийклмнопрстуфхцчшщъыьэюя') == \
        'abvgdeyozhziyklmnoprstufkhtschshshchyeyuya'
    assert i18n_translit_cyr('АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ') == \
        'ABVGDEYoZhZIYKLMNOPRSTUFKhTsChShShchYEYuYa'


def test_cyr_non_cyrillic_mirror_and_empty():
    """Латиница/цифры зеркалом; None и пусто — пустая строка (слак без падения)."""
    assert i18n_translit_cyr('abc-123!') == 'abc-123!'
    assert i18n_translit_cyr(None) == ''
    assert i18n_translit_cyr('') == ''


# ————— CLI —————

def test_cli_default_is_kmu_table(monkeypatch, capsys):
    """Без флага — КМУ № 55: аргументы склеиваются пробелом, г→h, й в слове→i."""
    monkeypatch.setattr(sys, 'argv', ['i18n_', 'Гетьман', 'Сагайдачний'])
    runpy.run_path(mod.__file__, run_name='__main__')
    assert capsys.readouterr().out.strip() == 'Hetman Sahaidachnyi'


def test_cli_cyr_switches_table(monkeypatch, capsys):
    """`--cyr` — простая таблица: г→g и й→y позиционно, id'ешник другой."""
    monkeypatch.setattr(sys, 'argv', ['i18n_', '--cyr', 'Гетьман', 'Сагайдачний'])
    runpy.run_path(mod.__file__, run_name='__main__')
    assert capsys.readouterr().out.strip() == 'Getman Sagaydachniy'
