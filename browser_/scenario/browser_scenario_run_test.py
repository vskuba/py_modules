"""Тесты исполнителя прогона `browser_scenario_run` — офлайн, браузера нет.

Страница, пул сессий и применение шага подставные: проверяется распорядок прогона —
порядок шагов, остановка на первом отказе, шаги `optional`, слои значений, замазывание
секретов, судьба сессии и плёнка. Сам механизм шага — в `browser_scenario_step_test.py`.
"""
import asyncio

import pytest

import browser_.scenario.browser_scenario_run as run
from browser_.scenario.browser_scenario import BrowserScenario, BrowserScenarioStep


class _Page:
    """Страница-подделка: адрес, счёт скриншотов, кадры по плану."""

    def __init__(self, url='https://site/page', shots=None, shot_fail=False, closed=False):
        self.url = url
        self.closed = closed
        self.shots = list(shots) if shots else []
        self.shot_fail = shot_fail
        self.calls = 0

    def is_closed(self):
        return self.closed

    async def screenshot(self, **kw):
        self.calls += 1
        if self.shot_fail:
            raise RuntimeError('страница недоступна')
        return self.shots.pop(0) if self.shots else bytes([self.calls])


class _Pool:
    """Пул сессий-подделка: открытие, поиск, закрытие — с записью вызовов."""

    def __init__(self, entries=None):
        self.entries = entries or {}
        self.opened, self.closed = [], []

    async def open(self, name='', proxy='', user_agent='', extra_headers=None, site_id=0):
        self.opened.append({'name': name, 'proxy': proxy, 'user_agent': user_agent,
                            'extra_headers': extra_headers, 'site_id': site_id})
        sid = 'own-1'
        self.entries[sid] = {'session_id': sid, 'page': _Page()}
        return {'session_id': sid}

    def get(self, session_id):
        return self.entries.get(session_id)

    async def close(self, session_id):
        self.closed.append(session_id)
        self.entries.pop(session_id, None)


def _scenario(*steps, name='тест'):
    return BrowserScenario(name=name, steps=list(steps))


def _goto(url='https://site/x'):
    return BrowserScenarioStep(action='goto', url=url)


def _extract(name='v', value='значение', **kw):
    return BrowserScenarioStep(action='extract', selector='.t', name=name, **kw)


def _wire(monkeypatch, pool=None, apply=None):
    """Ставит подделки в модуль прогона; возвращает (пул, список применённых шагов)."""
    pool = pool or _Pool()
    pool.entries.setdefault('s1', {'session_id': 's1', 'page': _Page()})
    applied = []

    async def fake_apply(page, step, values, state):
        applied.append((step, dict(values)))
        return await apply(page, step, values, state) if apply else ''

    monkeypatch.setattr(run, 'browser_pool_session_open', pool.open)
    monkeypatch.setattr(run, 'browser_pool_session_get', pool.get)
    monkeypatch.setattr(run, 'browser_pool_session_close', pool.close)
    monkeypatch.setattr(run, 'browser_scenario_step_apply', fake_apply)
    monkeypatch.setattr(run, 'image_film_same', lambda a, b: a == b and bool(a))
    monkeypatch.setattr(run, 'image_uri_make', lambda raw: f'<{raw!r}>')
    # Сниматели наружу не нужны: слушателя в подделке не было.
    monkeypatch.setattr(run, 'browser_scenario_net_stop', lambda page, net: None)
    monkeypatch.setattr(run, 'browser_console_stop', lambda state: None)
    return pool, applied


def _run(scenario, **kw):
    return asyncio.run(run.browser_scenario_run(scenario, **kw))


# ————— распорядок шагов —————

def test_steps_run_in_order_and_named_values_land_in_extract(monkeypatch):
    """Шаги идут по порядку; именованный результат попадает в `extract` по имени."""
    async def apply(page, step, values, state):
        return {'title': 'Привет', 'rows': [{'a': 1}, {'a': 2}]}.get(step.name, '')

    pool, applied = _wire(monkeypatch, apply=apply)
    scenario = _scenario(_goto(),
                         BrowserScenarioStep(action='extract', selector='.h', name='title'),
                         BrowserScenarioStep(action='extract', selector='.r', name='rows'))
    got = _run(scenario, session_id='s1', film=False)

    assert [step.action for step, _ in applied] == ['goto', 'extract', 'extract']
    assert got['status'] == 'ok' and got['error'] == '' and got['step_no'] == 0
    assert got['extract'] == {'title': 'Привет', 'rows': [{'a': 1}, {'a': 2}]}
    assert [r['index'] for r in got['steps']] == [1, 2, 3]
    assert got['url'] == 'https://site/page' and got['session_id'] == 's1'


def test_rows_step_shows_count_in_trace_but_full_data_in_extract(monkeypatch):
    """Список в трассе — только счётом, сами записи — в `data`/`extract`: журнал не задваивается."""
    rows = [{'url': 'u'}] * 3

    async def apply(page, step, values, state):
        return rows

    _wire(monkeypatch, apply=apply)
    scenario = _scenario(BrowserScenarioStep(action='extract', selector='.r', name='items'))
    got = _run(scenario, session_id='s1', film=False)

    assert got['steps'][0]['value'] == 'записей: 3'
    assert got['steps'][0]['data'] == rows
    assert got['extract']['items'] == rows


def test_first_failed_step_stops_the_run(monkeypatch):
    """Отказ шага обрывает прогон: дальше шаги рассчитывать не на что."""
    async def apply(page, step, values, state):
        if step.action == 'fill':
            raise ValueError('элемента нет')
        return ''

    pool, applied = _wire(monkeypatch, apply=apply)
    scenario = _scenario(_goto(),
                         BrowserScenarioStep(action='fill', selector='.f', value='x'),
                         _goto('https://site/y'))
    got = _run(scenario, session_id='s1', film=False)

    assert len(applied) == 2, 'третий шаг выполняться не должен'
    assert got['status'] == 'error' and got['step_no'] == 2
    assert 'элемента нет' in got['error']
    assert got['steps'][1]['ok'] is False and got['steps'][1]['index'] == 2


def test_optional_step_failure_does_not_stop_the_run(monkeypatch):
    """Баннер мог и не появиться: отказ optional-шага не сбой, прогон идёт дальше."""
    async def apply(page, step, values, state):
        if step.action == 'click':
            raise RuntimeError('баннера нет')
        return ''

    pool, applied = _wire(monkeypatch, apply=apply)
    scenario = _scenario(_goto(),
                         BrowserScenarioStep(action='click', selector='.cookie', optional=True),
                         _goto('https://site/y'))
    got = _run(scenario, session_id='s1', film=False)

    assert len(applied) == 3 and got['status'] == 'ok' and got['step_no'] == 0
    assert got['steps'][1]['ok'] is True and got['steps'][1]['optional'] is True


def test_error_text_is_capped(monkeypatch):
    """Сообщение Playwright с call log не растянёт журнал: в трассе — предел знаков."""
    async def apply(page, step, values, state):
        raise RuntimeError('E' * 5000)

    _wire(monkeypatch, apply=apply)
    got = _run(_scenario(_goto()), session_id='s1', film=False)

    assert len(got['steps'][0]['error']) == run.BROWSER_SCENARIO_RUN_ERROR_LIMIT


# ————— значения и секреты —————

def test_missing_variables_raise_before_any_session_opens(monkeypatch):
    """Переменной нет — отказ до первого шага и до открытия вкладки: логин не начнётся."""
    pool, applied = _wire(monkeypatch)
    scenario = _scenario(BrowserScenarioStep(action='fill', selector='.login', value='{{user}}'))

    with pytest.raises(ValueError, match='user'):
        _run(scenario)

    assert pool.opened == [] and applied == []


def test_variables_and_secrets_reach_the_step_together(monkeypatch):
    """`variables` и `secrets` сливаются в одни значения шага."""
    pool, applied = _wire(monkeypatch)
    scenario = _scenario(_goto())
    _run(scenario, session_id='s1', film=False,
         variables={'a': 'явное'}, secrets={'b': 'секрет'})

    assert applied[0][1] == {'a': 'явное', 'b': 'секрет'}


def test_secret_never_reaches_the_trace(monkeypatch):
    """Пароль не ездит в журнале: цель — до подстановки, текст ошибки замазан."""
    async def apply(page, step, values, state):
        raise RuntimeError('Timeout waiting for fill("hunter2")')

    _wire(monkeypatch, apply=apply)
    scenario = _scenario(BrowserScenarioStep(action='fill', selector='input#pass',
                                            value='{{password}}'))
    got = _run(scenario, session_id='s1', film=False, secrets={'password': 'hunter2'})

    record = got['steps'][0]
    assert record['target'] == 'input#pass'
    assert 'hunter2' not in record['error'] and '***' in record['error']


def test_secret_masked_in_collected_data(monkeypatch):
    """Секрет, вернувшийся собранными записями, замазан и в `data`, и в `extract`."""
    async def apply(page, step, values, state):
        return [{'login': 'ivan', 'pass': 'hunter2'}]

    _wire(monkeypatch, apply=apply)
    scenario = _scenario(BrowserScenarioStep(action='extract', selector='.r', name='d'))
    got = _run(scenario, session_id='s1', film=False, secrets={'password': 'hunter2'})

    assert got['steps'][0]['data'] == [{'login': 'ivan', 'pass': '***'}]
    assert got['extract']['d'] == [{'login': 'ivan', 'pass': '***'}]


# ————— судьба сессии —————

def test_own_session_is_closed_after_the_run(monkeypatch):
    """Свою временную вкладку прогон гасит за собой."""
    pool, _ = _wire(monkeypatch)
    got = _run(_scenario(_goto()), film=False)

    assert got['session_kept'] is False and pool.closed == ['own-1']
    assert pool.opened[0]['name'].startswith('сценарий:')


def test_keep_session_leaves_own_session_alive(monkeypatch):
    """`keep_session` — вкладка живёт после прогона: на неё продолжат следующий поход."""
    pool, _ = _wire(monkeypatch)
    got = _run(_scenario(_goto()), film=False, keep_session=True)

    assert got['session_kept'] is True and pool.closed == []


def test_foreign_session_is_never_closed(monkeypatch):
    """Чужую сессию — ту, что открыл человек, — прогон не трогает никогда."""
    page = _Page()
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': page}})
    _wire(monkeypatch, pool=pool)
    got = _run(_scenario(_goto()), session_id='s1', film=False)

    assert got['session_kept'] is True and pool.closed == [] and pool.entries


def test_unknown_session_raises_keyerror(monkeypatch):
    pool, _ = _wire(monkeypatch)
    with pytest.raises(KeyError):
        _run(_scenario(_goto()), session_id='нет-такой')


def test_closed_page_raises_runtime_error(monkeypatch):
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': _Page(closed=True)}})
    _wire(monkeypatch, pool=pool)
    with pytest.raises(RuntimeError, match='закрыта'):
        _run(_scenario(_goto()), session_id='s1')


def test_watch_state_lives_on_the_session_not_the_run(monkeypatch):
    """Состояние наблюдателей — на сессии: второй поход видит то же состояние net-съёма."""
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': _Page()}})
    _wire(monkeypatch, pool=pool)
    _run(_scenario(_goto()), session_id='s1', film=False)
    first = pool.entries['s1']['scenario_watch']
    _run(_scenario(_goto()), session_id='s1', film=False)

    assert pool.entries['s1']['scenario_watch'] is first, 'второй поход завёл своё состояние'


# ————— плёнка —————

def test_film_off_takes_no_shots(monkeypatch):
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': _Page()}})
    _wire(monkeypatch, pool=pool)
    got = _run(_scenario(_goto(), _goto()), session_id='s1', film=False)

    assert pool.entries['s1']['page'].calls == 0
    assert got['frames'] == [] and got['frame_steps'] == []


def test_identical_shots_are_not_repeated_and_marks_answer_for_the_label(monkeypatch):
    """Одинаковые кадры не копятся; `frame_steps` — номера шагов, а не порядки кадров."""
    page = _Page(shots=[b'A', b'A', b'B'])
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': page}})
    _wire(monkeypatch, pool=pool)
    got = _run(_scenario(_goto(), _goto(), _goto()), session_id='s1', film=True)

    assert got['frame_steps'] == [1, 3], 'третий кадр — не третий шаг'
    assert got['frames'] == ["<b'A'>", "<b'B'>"]


def test_shot_failure_does_not_break_the_run(monkeypatch):
    """Снимок упал — прогон идёт и отвечает как ни в чём не бывало: плёнка — свидетельство."""
    page = _Page(shot_fail=True)
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': page}})
    _wire(monkeypatch, pool=pool)
    got = _run(_scenario(_goto(), _goto()), session_id='s1', film=True)

    assert got['status'] == 'ok' and got['frames'] == []


def test_film_stops_at_the_cap(monkeypatch):
    """За пределом кадр не снимается даже запросом: лента ленты не дороже."""
    monkeypatch.setattr(run, 'BROWSER_SCENARIO_FILM_MAX', 2)
    page = _Page()
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': page}})
    _wire(monkeypatch, pool=pool)
    got = _run(_scenario(*[_goto()] * 5), session_id='s1', film=True)

    assert page.calls == 2 and len(got['frames']) == 2


def test_shot_of_a_failed_step_makes_the_film(monkeypatch):
    """Кадр упавшего шага в плёнке: главный вопрос к ней — на чём всё встало."""
    async def apply(page, step, values, state):
        if step.action == 'click':
            raise RuntimeError('нет кнопки')
        return ''

    page = _Page(shots=[b'A', b'B'])
    pool = _Pool(entries={'s1': {'session_id': 's1', 'page': page}})
    _wire(monkeypatch, apply=apply, pool=pool)
    got = _run(_scenario(_goto(), BrowserScenarioStep(action='click', selector='.go')),
               session_id='s1', film=True)

    assert got['status'] == 'error' and got['frame_steps'] == [1, 2]


# ————— HTTP-обёртка —————

def _request(**kw):
    return run.BrowserScenarioRunRequest(scenario=_scenario(_goto()), **kw)


def test_post_maps_session_and_variable_errors_to_http_codes(monkeypatch):
    """Код — про запрос, не про результат: нет сессии — 404, нет переменной — 422, закрыта — 409."""
    async def raiser(scenario, **kw):
        raise raiser.exc

    monkeypatch.setattr(run, 'browser_scenario_run', raiser)
    for exc, code in [(KeyError('s'), 404), (ValueError('нет x'), 422),
                      (RuntimeError('закрыта'), 409)]:
        raiser.exc = exc
        with pytest.raises(run.HTTPException) as e:
            asyncio.run(run.browser_scenario_run_post(_request(session_id='s')))
        assert e.value.status_code == code


def test_post_passes_through_failed_scenario_as_plain_ok(monkeypatch):
    """Сценарий, упавший на шаге, — обычный ответ: журнал собирается из тела, не из кода."""
    async def result(scenario, **kw):
        return {'status': 'error', 'steps': [], 'error': 'шаг встал', 'step_no': 2}

    monkeypatch.setattr(run, 'browser_scenario_run', result)
    got = asyncio.run(run.browser_scenario_run_post(_request()))

    assert got['status'] == 'error' and got['step_no'] == 2
