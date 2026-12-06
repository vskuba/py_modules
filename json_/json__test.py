"""Тесты `json_from_string`: вынимание JSON-объекта из грязного ответа LLM — офлайн, без сети.

Живая модель не нужна: на входе обычный текст, проверяются только ветки разборки —
срез до первой `{`, баланс скобок по хвосту, типы-неудачи и флаг `raise_on_error`.
Журнал подменён сборщиком строк: ни в файл, ни в stdout тесты не пишут.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import json_` спотыкается
# о соседний `json_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import json_.json_ as mod
from json_.json_ import json_from_string


@pytest.fixture(autouse=True)
def logged(monkeypatch):
    """Тихий `logger_info`: собирает строки вместо журнала; автодлявсех — шум не сочится."""
    lines = []
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **_: lines.append(str(msg)))
    return lines


# ————— уже разобранный вход и мусор вместо строки —————

def test_dict_passes_through_untouched():
    """Словарь на входе — тот же словарь на выходе, без перебора строк."""
    source = {'plan': ['шаг'], 'вложен': {'a': 1}}
    assert json_from_string(source) is source


def test_non_string_types_give_empty_dict(logged):
    """None, число, список, True — не строка и не dict: тихий `{}` без исключения."""
    for junk in (None, 42, [1, 2], 3.5, True):
        assert json_from_string(junk) == {}, junk
    assert logged == []   # на этом входе журнал не нужен


def test_non_string_raises_when_asked():
    """`raise_on_error` на чужом типе — ValueError с именем типа в тексте."""
    with pytest.raises(ValueError, match='NoneType'):
        json_from_string(None, raise_on_error=True)
    with pytest.raises(ValueError, match='list'):
        json_from_string([1], raise_on_error=True)


# ————— грязный текст: болтовня, обёртки, хвосты —————

def test_plain_object_parses():
    """Чистый объект — разбор без потерь, вложенность цела."""
    assert json_from_string('{"a": 1, "б": {"в": [1, 2]}}') == {'a': 1, 'б': {'в': [1, 2]}}


def test_chatter_before_object_is_cut():
    """«Готово, бла-бла. {…}» — префикс срезается до первой `{`."""
    assert json_from_string('Готово, бла-бла. {"план": "сделал"}') == {'план': 'сделал'}


def test_markdown_fence_is_cut():
    """Обёртка ```json — тот же срез: fence слева, хвост — веткой Extra data справа."""
    assert json_from_string('  \n```json\n{"a": 1}\n```  \n') == {'a': 1}


def test_text_after_object_is_cut_by_brace_balance():
    """Хвост после закрывающей скобки — ветка Extra data, объект берётся по балансу."""
    assert json_from_string('{"a": 1}\n\nПроверь: всё в порядке') == {'a': 1}


def test_braces_inside_string_values_do_not_fool_balance():
    """`}` и `{` внутри строк, в том числе экранированные, — не границы объекта."""
    assert json_from_string('{"a": "тут } и { внутри", "b": {"c": 1}} хвост { мусор') == \
        {'a': 'тут } и { внутри', 'b': {'c': 1}}
    assert json_from_string('{"q": "a\\"}b"} хвост') == {'q': 'a"}b'}


def test_two_objects_takes_the_first():
    """Два объекта подряд — берётся первый, второй — часть мусорного хвоста."""
    assert json_from_string('{"a": 1} {"b": 2}') == {'a': 1}


def test_recovered_object_does_not_raise_although_asked():
    """Хвост отрезан успешно — объект возвращается, `raise_on_error` молчит."""
    assert json_from_string('{"a": 1} хвост', raise_on_error=True) == {'a': 1}


def test_control_chars_in_strings_allowed_by_nonstrict():
    """`strict=False`: переводы строк внутри значений — не ошибка разбора."""
    assert json_from_string('{"a": "строка\nв две\nчерты"}') == {'a': 'строка\nв две\nчерты'}


# ————— неудачи —————

def test_top_level_array_and_primitive_are_errors(logged):
    """Массив и примитив верхнего уровня — `{}` и предупреждающая строка в журнал."""
    assert json_from_string('[1, 2]') == {}
    assert json_from_string('42') == {}
    assert len(logged) == 2 and all('Ожидался JSON-объект' in line for line in logged)


def test_non_dict_types_up_top_raise_when_asked():
    """Те же массив и примитив с флагом — TypeError, а не тихий `{}`."""
    with pytest.raises(TypeError):
        json_from_string('[1, 2]', raise_on_error=True)
    with pytest.raises(TypeError):
        json_from_string('"строкой"', raise_on_error=True)


def test_junk_without_braces_gives_empty_dict():
    """Текст без единой `{` — молчаливый `{}`, если флаг не поднят."""
    assert json_from_string('совсем не json') == {}


def test_unterminated_object_raises_only_when_asked():
    """Объект без закрывающей скобки — `{}` тихо, JSONDecodeError по флагу."""
    assert json_from_string('{"a": 1') == {}
    with pytest.raises(ValueError):   # JSONDecodeError — потомок ValueError
        json_from_string('{"a": 1', raise_on_error=True)


def test_first_brace_inside_chatter_is_known_limitation():
    """Срез до ПЕРВОЙ `{` — известная граница метода: `{` в болтовне ломает разбор."""
    assert json_from_string('текст {вот так {"a": 1}') == {}


def test_empty_strings_give_empty_dict_even_when_asked():
    """Пустая и пробельная строки — `{}` и без исключений: разбирать нечего, это не ошибка."""
    assert json_from_string('') == {}
    assert json_from_string('   \n ', raise_on_error=True) == {}


@pytest.mark.xfail(strict=True, reason='BUG: ветка JSONDecodeError в json_.py зовёт logger_info '
                                       'дважды идентичным блоком (строки 98-102 и 103-107) — '
                                       'какой бы то ни было провал пишется в журнал удвоенно')
def test_parse_failure_is_logged_once(logged):
    """Один провал разбора — одна строка в журнале, а не две копии стека."""
    assert json_from_string('мусор без скобок') == {}
    assert len(logged) == 1
