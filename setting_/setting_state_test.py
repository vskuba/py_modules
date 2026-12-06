"""`setting_state_test`: JSON-состояние над `setting_` — разборка, дефолты, dynamic=1.

`setting_get`/`setting_set`/`setting_delete` подменены в пространстве имён модуля:
база не нужна, проверяется приём слоя — разобрать JSON, долить дефолтами,
записать с `dynamic=1` и человекочитаемым юникодом, ошибиться — назвать причину.
"""
import asyncio
import json
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import setting_` спотыкается
# о соседний `setting_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import setting_.setting_state as mod


def _row(monkeypatch, raw):
    """Строка настройки — подделка: `setting_get` отдаёт `raw` как есть."""
    async def fake_get(key, default=None, **kw):
        return raw
    monkeypatch.setattr(mod, 'setting_get', fake_get)


def _recorder(monkeypatch, raw=None):
    """Читаем `raw`, запись собираем в список `writes` кортежами (key, value, kwargs)."""
    _row(monkeypatch, raw)
    writes = []

    async def fake_set(key, value, **kw):
        writes.append((key, value, kw))
        return True

    async def fake_delete(key, **kw):
        writes.append((key, None, kw))

    monkeypatch.setattr(mod, 'setting_set', fake_set)
    monkeypatch.setattr(mod, 'setting_delete', fake_delete)
    return writes


# ————— setting_state: чтение —————


def test_state_absent_row_is_defaults_copy(monkeypatch):
    """Строки нет — ответ живёт на дефолтах и это копия: круг не портит шаблон."""
    _row(monkeypatch, '')
    defaults = {'active': False, 'shifts': []}

    state = asyncio.run(mod.setting_state('circle.search', defaults))

    assert state == {'active': False, 'shifts': []}
    state['active'] = True
    assert defaults['active'] is False


def test_state_without_row_and_without_defaults_is_empty_dict(monkeypatch):
    """Ни строки, ни дефолтов — пустой dict, а не None: звено круга без развилки."""
    _row(monkeypatch, '')
    assert asyncio.run(mod.setting_state('k')) == {}


def test_state_saved_wins_over_defaults(monkeypatch):
    """Ключ в ключ: сохранённое перекрывает дефолт, недостающие ключи доливаются."""
    _row(monkeypatch, json.dumps({'last_run': '2026-12-05', 'active': True}))

    state = asyncio.run(mod.setting_state(
        'circle.search', {'active': False, 'reason': None}))

    assert state == {'active': True, 'reason': None, 'last_run': '2026-12-05'}


def test_state_without_defaults_returns_saved_as_is(monkeypatch):
    """Дефолтов нет — что в строке, то и ответ."""
    _row(monkeypatch, '{"a": 1}')
    assert asyncio.run(mod.setting_state('k')) == {'a': 1}


def test_state_garbage_names_key_and_is_not_json(monkeypatch):
    """В строке мусор — ValueError называет ключ и говорит, что там не JSON."""
    _row(monkeypatch, 'руками вбитый текст {')

    with pytest.raises(ValueError) as err:
        asyncio.run(mod.setting_state('circle.search'))
    assert "'circle.search'" in str(err.value)
    assert 'не JSON' in str(err.value)


@pytest.mark.parametrize('raw, type_name', [
    ('[1, 2]', 'list'),
    ('123', 'int'),
    ('"текст"', 'str'),
    ('null', 'NoneType'),
])
def test_state_valid_json_but_not_object_is_rejected(monkeypatch, raw, type_name):
    """JSON валиден, но это не объект — то же ValueError с именем типа."""
    _row(monkeypatch, raw)

    with pytest.raises(ValueError) as err:
        asyncio.run(mod.setting_state('k'))
    assert 'не объект JSON' in str(err.value)
    assert type_name in str(err.value)


def test_state_error_shows_only_first_80_chars(monkeypatch):
    """Длинный мусор в ошибке обрезается: в сообщение попадают первые 80 символов."""
    _row(monkeypatch, 'y' * 200)

    with pytest.raises(ValueError) as err:
        asyncio.run(mod.setting_state('k'))
    assert 'y' * 80 in str(err.value)
    assert 'y' * 81 not in str(err.value)


# ————— setting_state_patch —————


def test_patch_merges_returns_and_saves(monkeypatch):
    """Патч поверх сохранённого: итог вернулся, та же пара ключей уехала в базу."""
    writes = _recorder(monkeypatch, json.dumps({'a': 1}))

    state = asyncio.run(mod.setting_state_patch('circle.search', {'b': 2}))

    assert state == {'a': 1, 'b': 2}
    [(key, value, kw)] = writes
    assert key == 'circle.search'
    assert json.loads(value) == {'a': 1, 'b': 2}
    assert kw.get('dynamic') == 1


def test_patch_over_empty_row_starts_from_defaults(monkeypatch):
    """Состояния ещё нет — патч ложится на дефолты, а не на пустой dict."""
    writes = _recorder(monkeypatch, '')

    state = asyncio.run(mod.setting_state_patch('k', {'active': True},
                                                defaults={'active': False, 'tz': 'UTC'}))

    assert state == {'active': True, 'tz': 'UTC'}
    assert json.loads(writes[0][1]) == {'active': True, 'tz': 'UTC'}


def test_patch_keeps_unmentioned_keys(monkeypatch):
    """Патч правит свои ключи и не трогает чужие — состояние не теряется на полпути."""
    _recorder(monkeypatch, json.dumps({'last_run': 'X', 'active': True}))

    state = asyncio.run(mod.setting_state_patch('k', {'active': False}))

    assert state == {'last_run': 'X', 'active': False}


def test_patch_written_with_dynamic_flag(monkeypatch):
    """Запись идёт с `dynamic=1` — иначе состояние человека лезет на страницу настроек."""
    writes = _recorder(monkeypatch, '')
    asyncio.run(mod.setting_state_patch('k', {'a': 1}))
    assert writes[0][2].get('dynamic') == 1


def test_patch_saves_unicode_readable(monkeypatch):
    """ensure_ascii=False: кириллица в JSON лежит буквами, а не `\\uXXXX`."""
    writes = _recorder(monkeypatch, '')

    asyncio.run(mod.setting_state_patch('k', {'reason': 'нет смены'}))

    assert 'нет смены' in writes[0][1]
    assert '\\u' not in writes[0][1]


def test_patch_on_garbage_raises_without_write(monkeypatch):
    """Читаем битое состояние — ошибка до записи: руками написанное не затираем."""
    writes = _recorder(monkeypatch, 'не json {')

    with pytest.raises(ValueError):
        asyncio.run(mod.setting_state_patch('k', {'a': 1}))
    assert writes == []


# ————— setting_state_clear —————


def test_clear_removes_the_row(monkeypatch):
    """Снятие состояния — delete по тому же ключу без лишних параметров."""
    writes = _recorder(monkeypatch)

    assert asyncio.run(mod.setting_state_clear('circle.search')) is None
    [(key, value, kw)] = writes
    assert key == 'circle.search' and value is None and kw == {}
