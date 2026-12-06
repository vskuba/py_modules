"""Тесты точечной правки сценария — офлайн: база подменена, операции считаются по-настоящему.

`browser_scenario_get`/`browser_scenario_save` — единственное, чего здесь нет; список
шагов режут и вставляют настоящие функции модуля. Проверяется в первую очередь то,
за что правка руками платит данными: номер шага вне списка, чужое поле в шаге и
операция, добравшаяся до базы, — это перезаписанный или потерянный шаг.
"""
import asyncio

import pytest

import browser_.scenario.browser_scenario_edit as edit_mod
from browser_.scenario.browser_scenario_edit import (browser_scenario_edit,
                                                     browser_scenario_steps_table)
from browser_.scenario.browser_scenario_edit import _step_op


# ————— одна операция над списком —————

def test_set_merges_fields_and_keeps_the_rest():
    """Правка точечная: меняем `selector`, шаг целиком остаётся на месте."""
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'fill', 'selector': '#a', 'value': 'x'}]

    out = _step_op(steps, {'op': 'set', 'no': 2, 'step': {'selector': '#b'}})

    assert out[1] == {'action': 'fill', 'selector': '#b', 'value': 'x'}
    assert out[0] == {'action': 'goto', 'url': 'u'}


def test_set_of_foreign_field_refuses_and_leaves_the_step_intact():
    """`comment` у шага не бывает: молча приняв его, правка вернула бы сценарий,
    который не пройдёт схему при сохранении, — и всё это уже после записи."""
    steps = [{'action': 'click', 'selector': '.a'}]

    with pytest.raises(ValueError, match='чужие поля'):
        _step_op(steps, {'op': 'set', 'no': 1, 'step': {'comment': 'потом разберёмся'}})

    assert steps == [{'action': 'click', 'selector': '.a'}]


def test_insert_goes_before_the_numbered_step():
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'}]

    out = _step_op(steps, {'op': 'insert', 'no': 2,
                           'step': {'action': 'hover', 'selector': '.menu'}})

    assert [one['action'] for one in out] == ['goto', 'hover', 'click']


def test_insert_one_past_the_end_appends():
    """`no` = шагов + 1 — это «в конец»: иначе единственный способ дописать шаг —
    вставка перед выдуманным."""
    steps = [{'action': 'goto', 'url': 'u'}]

    out = _step_op(steps, {'op': 'insert', 'no': 2, 'step': {'action': 'read_text', 'name': 'x'}})

    assert [one['action'] for one in out] == ['goto', 'read_text']


def test_insert_rejects_action_outside_registry():
    with pytest.raises(ValueError, match='не из реестра'):
        _step_op([{'action': 'goto', 'url': 'u'}],
                 {'op': 'insert', 'no': 1, 'step': {'action': 'screenshot'}})


def test_insert_rejects_unknown_field():
    with pytest.raises(ValueError, match='чужие поля'):
        _step_op([{'action': 'goto', 'url': 'u'}],
                 {'op': 'insert', 'no': 1, 'step': {'action': 'hover', 'xpath': '//a'}})


def test_rm_drops_the_step_and_leaves_the_order():
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'wait_ms', 'value': '500'},
             {'action': 'click', 'selector': '.a'}]

    out = _step_op(steps, {'op': 'rm', 'no': 2})

    assert [one['action'] for one in out] == ['goto', 'click']
    assert len(steps) == 3, 'список вызывающего не должен меняться на глазах'


def test_move_repositions_in_the_final_numbering():
    """`to` — номер в ИТОГОВОМ списке: шаг 3 на место 1 и шаг 2 на место 3."""
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'},
             {'action': 'click', 'selector': '.b'}]

    moved_first = _step_op(steps, {'op': 'move', 'no': 3, 'to': 1})

    assert [one['action'] for one in moved_first] == ['click', 'goto', 'click']
    assert moved_first[0]['selector'] == '.b' and moved_first[2]['selector'] == '.a'
    moved = _step_op(steps, {'op': 'move', 'no': 1, 'to': 3})
    assert [one['action'] for one in moved] == ['click', 'click', 'goto']


def test_move_onto_itself_changes_nothing():
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'}]
    assert _step_op(steps, {'op': 'move', 'no': 2, 'to': 2}) == steps


def test_operation_outside_the_four_is_named():
    """`swap` — не операция: отказ обязан назвать те, что бывают, а не молчать."""
    with pytest.raises(ValueError, match=r"не знаю операцию 'swap'"):
        _step_op([{'action': 'goto', 'url': 'u'}], {'op': 'swap', 'no': 1})


@pytest.mark.parametrize('one', [
    {'op': 'rm', 'no': 0},                                          # нет нуля-шага
    {'op': 'rm', 'no': 4},                                          # и пятого нет
    {'op': 'insert', 'no': 4, 'step': {'action': 'goto', 'url': 'u'}},   # вставка — только на +1
    {'op': 'move', 'no': 1, 'to': 0},                               # «куда» вне списка
    {'op': 'move', 'no': 1, 'to': 3},                               # шагов 2, места 3 нет
])
def test_step_number_outside_the_list_is_refused(one):
    """Опечатка в номере — отказ, а не правка соседнего шага: за это правка руками
    и платила потерянными шагами."""
    with pytest.raises(ValueError, match='вне списка'):
        _step_op([{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'}], one)


# ————— таблица шагов —————

def test_table_numbers_steps_and_shows_the_target():
    """Номера — с единицы, как их показывает плёнка и панель: под них и правку дают."""
    rows = browser_scenario_steps_table([
        {'action': 'goto', 'url': 'https://site/login'},
        {'action': 'fill', 'selector': '#login', 'value': '{{login}}', 'optional': True},
        {'action': 'click', 'selector': '.buy', 'submit': True, 'shot': 'заказ'},
    ])

    assert rows[0] == '  1  goto  https://site/login'
    assert rows[1] == '  2  fill  #login  = {{login}}  +optional'
    assert rows[2] == '  3  click  .buy  +submit,shot=заказ'


def test_table_target_prefers_the_element_over_the_address():
    """Цель — один столбец: `selector` важнее `url`, `url` важнее `key`."""
    assert browser_scenario_steps_table([{'action': 'click', 'selector': '.a', 'url': 'u'}])[0] \
        == '  1  click  .a'
    assert browser_scenario_steps_table([{'action': 'press', 'key': 'Enter'}])[0] \
        == '  1  press  Enter'


def test_table_of_no_steps_is_empty():
    assert browser_scenario_steps_table([]) == []


# ————— правка целиком: чтение, операции, сохранение —————

def test_edit_applies_ops_in_order_and_saves_the_scenario(monkeypatch):
    saved = _store(monkeypatch, {'name': 'заказ', 'site_id': 7, 'goal': 'оформить',
                                 'start_url': 'https://site', 'variables': {'a': 'b'},
                                 'status': 'active', 'device': 'mobile',
                                 'steps': [{'action': 'goto', 'url': 'u'},
                                           {'action': 'click', 'selector': '.a'},
                                           {'action': 'fill', 'selector': '#x', 'value': 'y'}]})

    got = asyncio.run(browser_scenario_edit(11, [
        {'op': 'set', 'no': 3, 'step': {'value': '{{login}}'}},
        {'op': 'rm', 'no': 1},
        {'op': 'insert', 'no': 1, 'step': {'action': 'goto', 'url': 'https://site'}},
    ]))

    assert [one['action'] for one in got['steps']] == ['goto', 'click', 'fill']
    assert got['steps'][2]['value'] == '{{login}}'
    assert saved['kwargs'] == {'site_id': 7, 'goal': 'оформить', 'start_url': 'https://site',
                               'variables': {'a': 'b'}, 'status': 'active', 'scenario_id': 11,
                               'device': 'mobile'}
    assert saved['name'] == 'заказ'
    assert saved['steps'] == got['steps'], 'сохраняется ровно то, что показали'


def test_edit_refuses_before_touching_the_database(monkeypatch):
    """⚠ Операция вне списка — отказ ДО записи: список в базе остаётся нетронутым,
    а не половины сценария."""
    saved = _store(monkeypatch, {'name': 'n', 'steps': [{'action': 'goto', 'url': 'u'}]})

    with pytest.raises(ValueError, match='вне списка'):
        asyncio.run(browser_scenario_edit(1, [{'op': 'rm', 'no': 1}, {'op': 'rm', 'no': 9}]))

    assert saved['calls'] == 0


def test_edit_of_missing_scenario_raises_key_error(monkeypatch):
    _store(monkeypatch, None)
    with pytest.raises(KeyError):
        asyncio.run(browser_scenario_edit(404, [{'op': 'rm', 'no': 1}]))


def test_edit_does_not_mutate_the_steps_it_read(monkeypatch):
    """Читальщик мог отдать свои dict'ы из кэша: правка на месте изменила бы кэш,
    а не базу."""
    scenario = {'name': 'n', 'steps': [{'action': 'fill', 'selector': '#a', 'value': 'old'}]}
    _store(monkeypatch, scenario)

    asyncio.run(browser_scenario_edit(2, [{'op': 'set', 'no': 1, 'step': {'value': 'new'}}]))

    assert scenario['steps'][0]['value'] == 'old'


def test_edit_accepts_id_as_string(monkeypatch):
    """CLI передаёт номер строкой из аргументов — `int()` обязана стоять до базы."""
    saved = _store(monkeypatch, {'name': 'n', 'steps': [{'action': 'goto', 'url': 'u'}]})

    asyncio.run(browser_scenario_edit('12', []))

    assert saved['scenario_id'] == 12 and saved['kwargs']['scenario_id'] == 12


# ————— подставное хранилище —————

def _store(monkeypatch, scenario):
    """`browser_scenario_get`/`browser_scenario_save` из модуля правки: записали что —
    то и видно; `scenario` = None означает «сценария нет»."""
    seen = {'calls': 0, 'steps': None, 'name': None, 'kwargs': None, 'scenario_id': None}

    async def fake_get(scenario_id):
        seen['scenario_id'] = scenario_id
        if scenario is None:
            raise KeyError(scenario_id)
        return scenario

    async def fake_save(name, steps, **kwargs):
        seen['calls'] += 1
        seen['name'], seen['steps'], seen['kwargs'] = name, steps, kwargs
        return 11

    monkeypatch.setattr(edit_mod, 'browser_scenario_get', fake_get)
    monkeypatch.setattr(edit_mod, 'browser_scenario_save', fake_save)
    return seen
