"""Тесты шага `wait_turnstile` — офлайн, браузера нет: страница подставная."""
import asyncio

import pytest

from browser_.scenario import browser_scenario_step as step
from browser_.scenario.browser_scenario import BROWSER_SCENARIO_ACTIONS, BrowserScenarioStep


def test_действие_объявлено_в_схеме():
    assert BROWSER_SCENARIO_ACTIONS['wait_turnstile'] == ('selector',)

    # Без селектора шаг бессмыслен — схема обязана отказать, а не принять.
    with pytest.raises(Exception):
        BrowserScenarioStep(action='wait_turnstile')


@pytest.mark.parametrize(('value', 'grace', 'budget'), [
    ('', 15000, 240000),                    # пусто — оба умолчания
    ('5000', 5000, 240000),                 # одно число — это grace
    ('5000,60000', 5000, 60000),
    (' 7000 , 90000 ', 7000, 90000),        # пробелы не важны
    ('5000,', 5000, 240000),                # пустая вторая часть — умолчание
    ('abc', 15000, 240000),                 # мусор — оба умолчания, не отказ
    ('-5,х', 15000, 240000),                # отрицательное число — не число
    ('90000,30000', 90000, 90000),          # бюджет короче grace — сравниваем
])
def test_разбор_value(value, grace, budget):
    assert step._turnstile_limits(value) == (grace, budget)


def test_тихий_токен_без_человека(monkeypatch):
    """Токен есть сразу — фазы человека нет, виджет никто не трогает."""
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_READ_MS', 1)
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_POLL_MS', 1)
    clicks = _no_clicks(monkeypatch)

    answer = asyncio.run(step._step_wait_turnstile(_Page(appears_at=0), 'sel', '10,5000'))

    assert 'нужен человек' not in answer and not clicks


def test_нужен_человек_и_токен_пришёл(monkeypatch):
    """Grace кончился пустым — в трассе «нужен человек», один клик, warm-HEAD греется."""
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_READ_MS', 1)
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_POLL_MS', 1)
    clicks = _no_clicks(monkeypatch)
    page = _Page(appears_at=6)  # токен впишут на шестом чтении

    answer = asyncio.run(step._step_wait_turnstile(page, 'sel', '1,5000'))

    assert 'нужен человек' in answer and 'токен через' in answer
    assert len(clicks) == 1
    warmed = [js for js in page.evals if 'HEAD' in js]
    assert warmed, 'sticky-выход надо держать тёплым хотя бы раз за фазу человека'


def test_человек_не_успел(monkeypatch):
    """Бюджет истёк, поля пусты — TimeoutError с внятной строкой в трассу прогона."""
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_READ_MS', 1)
    monkeypatch.setattr(step, 'BROWSER_TURNSTILE_POLL_MS', 1)
    _no_clicks(monkeypatch)

    with pytest.raises(TimeoutError, match='капча: человек не успел'):
        asyncio.run(step._step_wait_turnstile(_Page(appears_at=10 ** 9), 'sel', '1,20'))


class _Page:
    """Страница-счётчик: `input_value` по селектору отвечает токеном с N-го чтения."""

    def __init__(self, appears_at):
        self.appears_at, self.reads, self.evals = appears_at, 0, []

    def locator(self, selector):
        return _Locator(self)

    async def evaluate(self, js, *args):
        self.evals.append(js)
        return ''


class _Locator:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    async def input_value(self, timeout=0):
        self.page.reads += 1
        return 'x' * 120 if self.page.reads >= self.page.appears_at else ''


def _no_clicks(monkeypatch):
    """Клик по виджету — на счётчик: сам `cloudflare_` в этом тесте не нужен."""
    clicks = []

    async def fake_click(page):
        clicks.append(page)
        return True

    monkeypatch.setattr(step, 'cloudflare_widget_click', fake_click)
    return clicks
