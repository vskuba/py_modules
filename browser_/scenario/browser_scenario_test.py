"""Тесты схемы сценария и чистых функций над шагами — офлайн, браузера и базы нет.

Здесь то, что решает судьбу прогона ещё до первого клика: что примет схема шага,
на как отрезаются паузы темпа и кадры, куда подставляются переменные. `random`
подменён, чтобы ритм был проверяем; живой браузер не нужен вовсе.
"""
import pytest

import browser_.scenario.browser_scenario as scenario_mod
from browser_.scenario.browser_scenario import (BROWSER_SCENARIO_ACTIONS,
                                                BROWSER_SCENARIO_DEVICES,
                                                BROWSER_SCENARIO_FIELDS_DEPTH,
                                                BROWSER_SCENARIO_STEP_TIMEOUT_MS,
                                                BrowserScenario, BrowserScenarioStep,
                                                browser_scenario_pace,
                                                browser_scenario_render,
                                                browser_scenario_split,
                                                browser_scenario_stages,
                                                browser_scenario_step_target,
                                                browser_scenario_variables_missing,
                                                browser_scenario_variables_used)


# ————— реестр действий —————

def test_registry_lists_every_action_by_its_fields():
    """Реестр — единственный источник того, без чего шаг бессмыслен."""
    assert BROWSER_SCENARIO_ACTIONS['goto'] == ('url',)
    assert BROWSER_SCENARIO_ACTIONS['fill'] == ('selector', 'value')
    assert BROWSER_SCENARIO_ACTIONS['extract_rows'] == ('selector', 'name', 'fields')
    # Парное «слежу → снимаю»: у слежения обязательных полей нет, у съёма — куда класть.
    assert BROWSER_SCENARIO_ACTIONS['net_watch'] == ()
    assert BROWSER_SCENARIO_ACTIONS['net_dump'] == ('name',)


def test_required_field_names_are_real_step_fields():
    """⚠ Проверка идёт `getattr(step, field, '')`: опечатка в имени поля означала бы
    шаг, который невозможно пройти, — схема отказывала бы всегда и всем."""
    fields = set(BrowserScenarioStep.model_fields)

    for action, required in BROWSER_SCENARIO_ACTIONS.items():
        assert all(one in fields for one in required), action


# ————— схема шага —————

def test_action_outside_registry_is_rejected():
    """Чего нет в реестре, того сценарий сделать не может — отказ схемы, а не молчок."""
    with pytest.raises(Exception, match='ожидается одно из'):
        BrowserScenarioStep(action='screenshot')
    with pytest.raises(Exception, match='click'):
        BrowserScenarioStep(action='screenshot')  # список допустимых — в том же тексте


@pytest.mark.parametrize(('action', 'kwargs', 'missing'), [
    ('goto', {}, 'url'),
    ('click', {}, 'selector'),
    ('fill', {'selector': '#a'}, 'value'),
    ('press', {}, 'key'),
    ('extract', {'selector': '#a'}, 'name'),
])
def test_step_without_its_required_field_is_named(action, kwargs, missing):
    """Отказ обязан называть поле: «шаг неверный» автору правки не подсказка."""
    with pytest.raises(Exception, match=f'не заполнено поле {missing}'):
        BrowserScenarioStep(action=action, **kwargs)


def test_extract_rows_without_fields_is_rejected():
    """⚠ Пустой список через `str()` даёт «[]» — непустую строку. Если проверка
    обязательности снова станет строковой, сбор без единого поля проходил бы схему
    и возвращал записи без содержимого."""
    with pytest.raises(Exception, match='не заполнено поле fields'):
        BrowserScenarioStep(action='extract_rows', selector='.card', name='items', fields=[])


def test_fields_outside_extract_rows_are_rejected():
    """У соседних действий `fields` молча ничего бы не делали — автор считал бы,
    что сбор настроен."""
    with pytest.raises(Exception, match='только у extract_rows'):
        BrowserScenarioStep(action='extract', selector='.a', name='x',
                            fields=[{'name': 'n', 'selector': 'b'}])


def test_fields_nesting_up_to_limit_accepted():
    """Ровно отведённая глубина — законна: список внутри записи внутри записи."""
    deep = _nest(BROWSER_SCENARIO_FIELDS_DEPTH)
    step = BrowserScenarioStep(action='extract_rows', selector='.card', name='rows',
                               fields=[deep])
    assert step.fields[0].fields[0].fields  # дерево доехало до схемы целым


def test_fields_nesting_deeper_than_limit_rejected():
    """Глубже — отказ при разборе, а не тысяча обращений к странице на прогоне."""
    with pytest.raises(Exception, match='вложены глубже'):
        BrowserScenarioStep(action='extract_rows', selector='.card', name='rows',
                            fields=[_nest(BROWSER_SCENARIO_FIELDS_DEPTH + 1)])


@pytest.mark.parametrize(('action', 'value', 'needs'), [
    ('wait_ms', '1500', None),
    ('wait_ms', '-1500', None),      # знак разрешён: прокрутка вверх, откат
    ('wait_ms', '', 'не заполнено'),  # обязательное поле — схема не пустит
    ('wait_ms', '2s', 'должно быть числом'),
    ('wait_ms', 'секунды', 'должно быть числом'),
    ('scroll', '900', None),
    ('scroll', '-900', None),
    ('scroll', 'вниз', 'должно быть числом'),
    ('wait_stable', '', None),        # пусто — умолчание покоя, это законно
    ('wait_stable', '2000', None),
    ('wait_stable', '2s', 'должно быть числом'),  # прошло бы схему и упало на прогоне
])
def test_timed_actions_need_a_number(action, value, needs):
    extra = {'selector': '.a'} if action == 'scroll' else {}
    if needs is None:
        assert BrowserScenarioStep(action=action, value=value, **extra).value == value
    else:
        with pytest.raises(Exception, match=needs):
            BrowserScenarioStep(action=action, value=value, **extra)


def test_step_timeout_limits_are_enforced():
    """Срок шага в вилке 0.1–120 с: ниже — гонка, выше — сценарий висит минутами."""
    assert BrowserScenarioStep(action='click', selector='.a').timeout_ms \
        == BROWSER_SCENARIO_STEP_TIMEOUT_MS == 10000
    for bad in (50, 120_001):
        with pytest.raises(Exception):
            BrowserScenarioStep(action='click', selector='.a', timeout_ms=bad)


# ————— схема сценария —————

def test_scenario_device_must_be_known():
    """Отпечаток и сценарий — пара: «tablet» означает, что карточку под него не подобрать."""
    assert BrowserScenario(name='n', steps=[{'action': 'goto', 'url': 'u'}],
                           device='mobile').device == 'mobile'
    assert 'any' in BROWSER_SCENARIO_DEVICES
    # Пустое поле — то же `any`: форма может прийти без строки.
    assert BrowserScenario(name='n', steps=[{'action': 'goto', 'url': 'u'}],
                           device='').device == 'any'
    with pytest.raises(Exception, match='устройство не из списка'):
        BrowserScenario(name='n', steps=[{'action': 'goto', 'url': 'u'}], device='tablet')


def test_scenario_without_name_or_steps_is_rejected():
    """Пустой сценарий гнать нечего, безымянный нечем найти."""
    with pytest.raises(Exception):
        BrowserScenario(name='n', steps=[])
    with pytest.raises(Exception):
        BrowserScenario(name='', steps=[{'action': 'goto', 'url': 'u'}])


# ————— деление: отправка и кадры —————

def test_split_without_submit_is_all_rehearsal():
    assert browser_scenario_split([{'action': 'goto'}, {'action': 'click', 'selector': '.a'}]) \
        == ([{'action': 'goto'}, {'action': 'click', 'selector': '.a'}], [])
    assert browser_scenario_split([]) == ([], [])


def test_split_cuts_at_first_submit_and_takes_the_tail():
    """Всё после первого необратимого шага — тоже отправка: страница «спасибо» без
    нажатия бессмысленна."""
    steps = [{'action': 'goto'}, {'action': 'fill', 'selector': '.a'},
             {'action': 'click', 'selector': '.buy', 'submit': True},
             {'action': 'wait_text', 'value': 'заказ'}]

    before, submitting = browser_scenario_split(steps)

    assert [one['action'] for one in before] == ['goto', 'fill']
    assert [one['action'] for one in submitting] == ['click', 'wait_text']


def test_split_reads_model_steps_too():
    """Шаги приходят и словарями (после правки), и моделями (сразу из схемы)."""
    steps = [BrowserScenarioStep(action='goto', url='u'),
             BrowserScenarioStep(action='click', selector='.buy', submit=True)]

    before, submitting = browser_scenario_split(steps)

    assert len(before) == 1 and len(submitting) == 1


def test_stages_cut_on_shot_and_carry_caption_with_selector():
    """Шаг с `shot` входит в СВОЙ отрезок: «заполнил → сняли» читается так же."""
    steps = [{'action': 'goto'},
             {'action': 'fill', 'selector': '.name', 'value': 'x', 'shot': 'данные',
              'shot_selector': 'form'},
             {'action': 'click', 'selector': '.next', 'shot': 'доставка'},
             {'action': 'click', 'selector': '.pay'}]

    stages = browser_scenario_stages(steps)

    assert [len(batch) for batch, _, _ in stages] == [2, 1, 1]
    assert stages[0][1:] == ('данные', 'form')
    # Селектор без признака — пустая строка, то есть «страница целиком».
    assert stages[1][1:] == ('доставка', '')
    assert stages[-1][1:] == ('', '')  # хвост подписывает вызывающий


# ————— темп —————

def test_pace_inserts_optional_pause_between_steps(monkeypatch):
    """Пауза — шаг `wait_ms` с флагом `optional`: ритм видит сайт, видит и трасса,
    а её отказ не повод не оформить заказ."""
    _fixed_pace(monkeypatch, 900)
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'fill', 'selector': '.a'}]

    paced = browser_scenario_pace(steps)

    assert [one['action'] for one in paced] == ['goto', 'wait_ms', 'fill']
    assert paced[1] == {'action': 'wait_ms', 'value': '900', 'optional': True}
    assert steps[1] == {'action': 'fill', 'selector': '.a'}, 'исходный список не тронут'


def test_pace_skips_pause_next_to_another_wait(monkeypatch):
    """⚠ Пауза перед паузой — три строки в трассе там, где смысл один. Чужое
    ожидание признаётся с ОБЕИХ сторон: проверка одной оставляла половину лишних."""
    _fixed_pace(monkeypatch, 900)
    steps = [{'action': 'click', 'selector': '.a'},
             {'action': 'wait_ms', 'value': '4000'},
             {'action': 'click', 'selector': '.b'}]

    assert [one['action'] for one in browser_scenario_pace(steps)] \
        == ['click', 'wait_ms', 'click']


@pytest.mark.parametrize('wait', ['wait_url', 'wait_text', 'wait_turnstile'])
def test_pace_keeps_pause_before_event_waits(monkeypatch, wait):
    """`wait_url` и `wait_text` ждут события, которого может и не быть мгновенно, —
    человеческая задержка перед ними осмысленна, в отличие от `wait_ms`."""
    _fixed_pace(monkeypatch, 900)
    steps = [{'action': 'click', 'selector': '.a'}, {'action': wait, 'url': '/x', 'value': 'x'}]

    assert [one['action'] for one in browser_scenario_pace(steps)] \
        == ['click', 'wait_ms', wait]


def test_pace_adds_nothing_before_first_step_or_to_a_short_run(monkeypatch):
    """Перед первым шагом ждать нечего; одному шагу пауза не нужна вовсе."""
    _fixed_pace(monkeypatch, 900)
    assert browser_scenario_pace([{'action': 'goto', 'url': 'u'}]) \
        == [{'action': 'goto', 'url': 'u'}]
    assert browser_scenario_pace([]) == []


def test_pace_spread_is_random_not_fixed(monkeypatch):
    """Ровные 800 мс между шагами — такая же примета машины, как и ноль."""
    drawn = _fixed_pace(monkeypatch, 900)
    browser_scenario_pace([{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'},
                           {'action': 'click', 'selector': '.b'}])

    assert drawn == [(scenario_mod.BROWSER_SCENARIO_PACE_MIN_MS,
                      scenario_mod.BROWSER_SCENARIO_PACE_MAX_MS)] * 2, \
        'пределы берутся как есть, по одному разу на паузу'


def test_pace_zero_means_off_and_swapped_bounds_are_fixed(monkeypatch):
    """Нулевой верх — темп выключен; перевёрнутые пределы — опечатка в настройке,
    она выпрямляется молча."""
    drawn = _fixed_pace(monkeypatch, 700)
    steps = [{'action': 'goto', 'url': 'u'}, {'action': 'click', 'selector': '.a'}]

    assert browser_scenario_pace(steps, low=0, high=0) == steps
    assert drawn == [], 'при выключенном темпе случайное число не тянется'

    browser_scenario_pace(steps, low=1500, high=300)
    assert drawn == [(300, 1500)]


# ————— переменные —————

def test_variables_used_lists_names_in_order_without_repeats():
    scenario = BrowserScenario(name='n', steps=[
        {'action': 'goto', 'url': 'https://site/{{path}}'},
        {'action': 'fill', 'selector': '#login', 'value': '{{login}}'},
        {'action': 'fill', 'selector': '#pw', 'value': '{{password}}'},
        {'action': 'fill', 'selector': '{{login}} input', 'value': 'x'},
        {'action': 'press', 'key': '{{button}}'},
    ])

    assert browser_scenario_variables_used(scenario) == ['path', 'login', 'password', 'button']


def test_variables_used_reads_marks_with_spaces_and_none_at_all():
    assert browser_scenario_variables_used(
        BrowserScenario(name='n', steps=[{'action': 'wait_text', 'value': '{{ a }}{{a }}'}])) \
        == ['a']
    assert browser_scenario_variables_used(
        BrowserScenario(name='n', steps=[{'action': 'wait_ms', 'value': '200'}])) == []


def test_variables_missing_names_what_blocks_the_run():
    """Проверка до первого шага: иначе вход успел бы открыть форму и только на
    пароле сказать, что его не передали."""
    scenario = BrowserScenario(name='n', steps=[
        {'action': 'fill', 'selector': '#login', 'value': '{{login}}'},
        {'action': 'fill', 'selector': '#pw', 'value': '{{password}}'}])

    assert browser_scenario_variables_missing(scenario, {'login': 'a'}) == ['password']
    assert browser_scenario_variables_missing(scenario, {'login': 'a', 'password': 'b'}) == []


def test_render_substitutes_known_and_keeps_unknown():
    """Неизвестное имя остаётся как есть — о нём уже сказал `..._missing`."""
    assert browser_scenario_render('a{{ b }}c{{x}}', {'b': 1}) == 'a1c{{x}}'
    assert browser_scenario_render('', {'b': 1}) == ''
    assert browser_scenario_render('обычный селектор', {}) == 'обычный селектор'
    # Фигурные скобки сами по себе (CSS, JSON) не трогается: подстановка только по имени.
    assert browser_scenario_render('.a{color:red}', {'a': 'X'}) == '.a{color:red}'


def test_step_target_points_at_the_page_not_at_the_value():
    """Цель идёт в журнал ДО подстановки: у `fill` журнал должен показать поле,
    а не то, что в него ввели (`{{password}}` в `value`)."""
    assert browser_scenario_step_target(
        BrowserScenarioStep(action='fill', selector='#pw', value='{{password}}')) == '#pw'
    assert browser_scenario_step_target(
        BrowserScenarioStep(action='goto', url='https://site/login')) == 'https://site/login'
    assert browser_scenario_step_target(
        BrowserScenarioStep(action='press', key='Enter')) == 'Enter'
    assert browser_scenario_step_target(
        BrowserScenarioStep(action='wait_text', value='заказ принят')) == 'заказ принят'


# ————— подставное —————

def _nest(depth):
    """Поле, вложенное `depth` уровней: `{name, selector, fields: [...]}`."""
    if depth <= 1:
        return {'name': f'f{depth}', 'selector': '.x'}
    return {'name': f'f{depth}', 'selector': '.x', 'fields': [_nest(depth - 1)]}


def _fixed_pace(monkeypatch, value):
    """`random.randint` на счётчик: видно, какие пределы дали и сколько раз тянули."""
    drawn = []

    def fake_randint(low, high):
        drawn.append((low, high))
        return value

    monkeypatch.setattr(scenario_mod.random, 'randint', fake_randint)
    return drawn
