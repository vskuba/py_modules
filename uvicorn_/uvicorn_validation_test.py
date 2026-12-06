"""Тесты `uvicorn_validation`: список ошибок pydantic — одной фразой по-человечески.

Модуль чистый, без сети: проверяется перевод по смыслу (тип + имя поля, а не
английский текст pydantic), имена полей из словаря и чужие как есть, отсечение
после трёх, дедупликация, заглавная первая буква и ответ-обработчик `detail`."""
import asyncio
import json

from fastapi.exceptions import RequestValidationError

from uvicorn_.uvicorn_validation import (uvicorn_validation_handler,
                                         uvicorn_validation_message)


def _error(kind, *loc, **ctx):
    error = {'type': kind, 'loc': list(loc), 'msg': 'English pydantic text'}
    if ctx:
        error['ctx'] = ctx
    return error


# ————— одна ошибка —————

def test_uvicorn_validation_missing_field_in_our_words():
    """`missing` — «Заполните пароль»: словарь имён, а не английский msg."""
    assert uvicorn_validation_message([_error('missing', 'body', 'password')]) \
        == 'Заполните пароль'


def test_uvicorn_validation_too_short_is_missing():
    """Пустая строка и `string_too_short` для человека одно и то же."""
    assert uvicorn_validation_message(
        [_error('string_too_short', 'body', 'username', min_length=1)]) \
        == 'Заполните логин'


def test_uvicorn_validation_names_limit_of_length():
    """Про длинное значение — с численной границей из ctx, а не «слишком длинно»."""
    assert uvicorn_validation_message(
        [_error('string_too_long', 'body', 'note', max_length=200)]) \
        == 'Пометка: слишком длинное значение (не больше 200 знаков)'


def test_uvicorn_validation_number_fields():
    """Не число, меньше границы — по-русски и с именем, границы из ctx."""
    assert uvicorn_validation_message([_error('int_parsing', 'query', 'limit')]) \
        == 'Количество: нужно число'
    assert uvicorn_validation_message(
        [_error('greater_than_equal', 'body', 'seconds', ge=0)]) \
        == 'Время прослушивания: значение не меньше 0'
    assert uvicorn_validation_message(
        [_error('greater_than', 'body', 'seconds', gt=5)]) \
        == 'Время прослушивания: значение должно быть больше 5'


def test_uvicorn_validation_unfamiliar_kind_still_names_field():
    """Род ошибки незнаком — общая фраза, но с именем поля: молчание хуже."""
    assert uvicorn_validation_message(
        [_error('extra_forbidden', 'body', 'site_id')]) == 'Сайт: неверное значение'


def test_uvicorn_validation_broken_json_body():
    """Тело не JSON — про тело, а не про поле: loc тут пустой."""
    assert uvicorn_validation_message([_error('json_invalid', 'body')]) \
        == 'Тело запроса не разобралось как JSON'


# ————— имена и пути полей —————

def test_uvicorn_validation_drops_where_and_keeps_what():
    """`body`/`query`/`path`/`header` — «где», человеку не нужен; индекс — тоже."""
    assert uvicorn_validation_message([_error('missing', 'header', 'site_id')]) \
        == 'Заполните сайт'
    assert uvicorn_validation_message(
        [_error('missing', 'body', 'items', 0, 'to')]) == 'Заполните номер собеседника'


def test_uvicorn_validation_unknown_field_shown_as_is():
    """Поля нет в словаре — показываем техническое имя: оно лучше «поле»."""
    assert uvicorn_validation_message([_error('missing', 'body', 'custom_thing')]) \
        == 'Заполните custom_thing'


def test_uvicorn_validation_without_field_name():
    """Имени нет вовсе — «поле», фраза не обрывается."""
    assert uvicorn_validation_message([_error('missing', 'body')]) \
        == 'Заполните поле'


# ————— список ошибок —————

def test_uvicorn_validation_joins_distinct_parts():
    """Несколько полей — одна фраза через точку с запятой, порядок как в ответе."""
    got = uvicorn_validation_message([_error('missing', 'body', 'password'),
                                      _error('int_parsing', 'query', 'limit')])
    assert got == 'Заполните пароль; количество: нужно число'


def test_uvicorn_validation_dedups_repeats():
    """Одно и то же слово дважды — не мозолит глаза: дубликат убран."""
    got = uvicorn_validation_message([_error('missing', 'body', 'username'),
                                      _error('string_too_short', 'body', 'login',
                                             min_length=1)])
    assert got == 'Заполните логин'


def test_uvicorn_validation_stops_after_three():
    """Больше трёх человек не читает — показываем первые, остальные молча за бортом."""
    got = uvicorn_validation_message([_error('missing', 'body', 'password'),
                                      _error('int_parsing', 'query', 'limit'),
                                      _error('json_invalid', 'body'),
                                      _error('missing', 'body', 'site_id')])
    assert got.split('; ') == ['Заполните пароль', 'количество: нужно число',
                               'тело запроса не разобралось как JSON']
    assert 'сайт' not in got.split('; ')


def test_uvicorn_validation_empty_says_something():
    """Списка нет вовсе — не пустая строка в форму, а общая фраза."""
    assert uvicorn_validation_message([]) == 'проверьте заполнение полей'
    assert uvicorn_validation_message(None) == 'проверьте заполнение полей'


# ————— ответ —————

def test_uvicorn_validation_handler_returns_detail():
    """Ответ — те же `{'detail': …}`, что у прочих отказов: страница не разбирает."""
    exc = RequestValidationError([{'type': 'missing', 'loc': ['body', 'password'],
                                   'msg': 'Field required', 'input': None}])
    response = asyncio.run(uvicorn_validation_handler(None, exc))
    assert response.status_code == 422
    assert json.loads(response.body) == {'detail': 'Заполните пароль'}
