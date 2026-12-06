"""Тесты `json_out`: человекочитаемый JSON наружу — кириллица буквами, даты путём `str()`.

Чистая сериализация без внешних систем: проверяются три обещания модуля —
`ensure_ascii=False`, отступы (включая `0` и `None`, свёрнутые в одну строку)
и несериализуемое, уезжающее `str()`-ом, а не отказом.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import json_` спотыкается
# о соседний `json_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from json_.json_ import json_from_string
from json_.json_out import json_out


def test_cyrillic_survives_as_letters():
    r"""Кириллица — буквами, `\uXXXX` в выводе не появляется."""
    out = json_out({'ключ': 'значение'})
    assert '"ключ": "значение"' in out
    assert '\\u' not in out


def test_default_indent_is_one_space_per_level():
    """Отступ по умолчанию — 1 пробел на уровень вложенности."""
    assert json_out({'a': {'b': 1}}) == '{\n "a": {\n  "b": 1\n }\n}'


def test_indent_two_grows_tree():
    """`indent=2` — древо шире вдвое, вложенность читается глазами."""
    assert json_out({'a': {'b': 1}}, indent=2) == '{\n  "a": {\n    "b": 1\n  }\n}'


def test_zero_and_none_indent_collapse_to_one_line():
    """`0` и `None` — одной строкой: `indent or None` сворачивает отступ в компактный вывод."""
    for indent in (0, None):
        out = json_out({'a': 1, 'b': [1, 2]}, indent=indent)
        assert out == '{"a": 1, "b": [1, 2]}', indent
        assert '\n' not in out


def test_path_datetime_and_custom_object_go_via_str():
    """Path, datetime и свой объект — через `default=str`, а не отказ сериализатора."""
    obj = {'путь': Path('/tmp/файл.txt'),
           'момент': datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
           'вещь': _Thing()}
    assert json.loads(json_out(obj, indent=0)) == {
        'путь': str(Path('/tmp/файл.txt')),
        'момент': str(datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)),
        'вещь': 'вещь!',
    }


def test_plain_string_and_scalars_quote_themselves():
    """Строка, числа, bool и null — валидный JSON верхнего уровня."""
    assert json_out('привет') == '"привет"'
    assert json_out([None, True, 1.5], indent=0) == '[null, true, 1.5]'


def test_empty_containers_render_empty():
    """Пустые dict и list — `{}` и `[]`, без мусора внутри."""
    assert json_out({}, indent=0) == '{}'
    assert json_out([], indent=0) == '[]'


def test_round_trip_back_through_json_from_string():
    """Обратная половина: объект, поданный наружу, читается `json_from_string` целиком."""
    obj = {'ключ': [1, 2, {'внутри': 'текст'}], 'флаг': False}
    assert json_from_string(json_out(obj)) == obj


class _Thing:
    """Объект без родства с JSON — наружу обязан уйти своим `str()`."""

    def __str__(self):
        return 'вещь!'
