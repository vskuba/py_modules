"""Тесты `round_.round_`: скелет круга — тик, дедлайн, отказ круга, отмена. Офлайн.

Часы и сон подставные: монотонное время крутится счётчиком, `asyncio.sleep` его
же и двигает. Так видны ровно правила скелета — сначала сон, потом дело; сон не
ниже нижней границы и не длиннее остатка до дедлайна; отказ одного круга не
роняет смену; отмена — роняет нарочно.
"""

# импорт `round_` спотыкается о соседний `round_.py`, когда pytest выставляет каталог
# в `sys.path`; разворачиваем пути так же, как делает `mysql_/mysql__test.py`.
import sys
from pathlib import Path

_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncio

import pytest

import round_.round_ as mod


# ————— слово журнала —————


def test_prefix_reads_and_strips(monkeypatch):
    """Пустой довод — только чтение; с доводом — чистит пробелы, задаёт, возвращает."""
    monkeypatch.setattr(mod, 'ROUND_PREFIX', 'round')

    assert mod.round_prefix() == 'round'
    assert mod.round_prefix('  dating  ') == 'dating'
    assert mod.round_prefix('') == 'dating'      # пусто — не трогает
    assert mod.round_prefix('   ') == 'dating'   # пробелы — тоже пусто
    assert mod.round_prefix_set('persona') == 'persona'


def test_log_line_carries_prefix_and_round_name(monkeypatch):
    """Строка отказа: `[слово] круг имя: текст` — по ней отказ ищут в общем журнале."""
    lines = _wire(monkeypatch, deadline=1, tick=1, body=_body_raise_once())

    assert len(lines) == 1
    assert lines[0][0].startswith('[round] круг my_round:')
    assert isinstance(lines[0][1], RuntimeError)


# ————— дедлайн —————


def test_deadline_is_monotonic_plus_hold(monkeypatch):
    """Дедлайн — монотонные часы плюс выдержка; строка выдержки тоже годится."""
    clock = _clock(monkeypatch, start=1000.0)

    assert mod.round_deadline(120) == pytest.approx(1120.0)
    assert mod.round_deadline('90') == pytest.approx(1090.0)


# ————— скелет: тики, границы, порядок —————


def test_ticks_until_deadline_then_stops(monkeypatch):
    """Тик 2 с до дедлайна 10 — пять заходов, и на дедлайне круг кончается сам."""
    clock = _clock(monkeypatch)
    seen = []

    async def body():
        seen.append(clock.t)

    _run(mod.round_loop(10.0, 2.0, 'r', body))

    assert seen == [2.0, 4.0, 6.0, 8.0, 10.0]
    assert clock.t == 10.0


def test_sleeps_before_first_work(monkeypatch):
    """Сначала сон, потом работа: в первую секунду смены тяжёлое не начинается."""
    clock = _clock(monkeypatch)
    calls = []

    async def body():
        calls.append(list(clock.events))

    _run(mod.round_loop(3.0, 3.0, 'r', body))

    assert clock.events == [('sleep', 3.0)]
    assert calls and calls[0][0][0] == 'sleep'


def test_last_sleep_clipped_to_remaining(monkeypatch):
    """Тик крупнее остатка: последний сон режется до дедлайна — смена не залётная."""
    clock = _clock(monkeypatch)
    seen = []

    async def body():
        seen.append(clock.t)

    _run(mod.round_loop(10.0, 3.0, 'r', body))

    assert [s for kind, s in clock.events if kind == 'sleep'] == [3.0, 3.0, 3.0, 1.0]
    assert seen == [3.0, 6.0, 9.0, 10.0]


def test_sleep_never_below_min_floor(monkeypatch):
    """Остаток — доли секунды: сон всё равно не ниже `ROUND_SLEEP_MIN_SEC`, без ротота CPU."""
    clock = _clock(monkeypatch)
    seen = []

    async def body():
        seen.append(clock.t)

    _run(mod.round_loop(0.2, 30.0, 'r', body))

    assert [s for kind, s in clock.events if kind == 'sleep'] == [mod.ROUND_SLEEP_MIN_SEC]
    assert seen == [mod.ROUND_SLEEP_MIN_SEC]      # один заход, дальше дедлайн пройден


# ————— отказы и отмена —————


def test_failure_logged_and_next_tick_continues(monkeypatch):
    """Отказ одного круга — в журнал, смена идёт: следующий тик зовёт `body` снова."""
    lines = _wire(monkeypatch, deadline=3, tick=1, body=_body_raise_once())

    assert len(lines) == 1                       # роняли один раз — и один раз записали


def test_failure_reaches_logger_with_frames(monkeypatch):
    """В журнал летит и исключение (`exc=`) — без кадров «NoneType …» беспомощен."""
    boom = KeyError('answer')
    lines = _wire(monkeypatch, deadline=1, tick=1,
                  body=_body_raise_once(boom))

    assert lines[0][0] == f"[round] круг my_round: {boom}"
    assert lines[0][1] is boom


def test_cancellation_is_not_swallowed(monkeypatch):
    """`CancelledError` — не отказ круга, а выключение: он обязан выйти наружу."""
    lines = []
    monkeypatch.setattr(mod, 'logger_exception', lambda msg, exc=None, **k: lines.append((msg, exc)))
    clock = _clock(monkeypatch)

    async def body():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        _run(mod.round_loop(10.0, 1.0, 'r', body))

    assert lines == []                           # выключение не пишется как отказ


# ————— круг с часовым смещением —————


def test_offset_loop_reloads_setting_every_tick(monkeypatch):
    """Смещение перечитывается каждым кругом: правка пояса видна не через час, а сразу."""
    _clock(monkeypatch)
    values = ['+3', '+2']
    asked = []
    got = []

    async def setting(key, default=None):
        asked.append((key, default))
        return values.pop(0)

    async def body(hours):
        got.append(hours)

    async def main():
        await mod.round_offset_loop(2.0, 1.0, 'r', body)

    monkeypatch.setattr(mod, 'setting_get', setting)
    _run(main())

    assert asked == [('timezone', '+0')] * 2     # имя настройки и дефолт — слойные
    assert got == [3, 2]                         # каждый круг — своё, а не первое


def test_offset_loop_custom_setting_key(monkeypatch):
    """Своё имя настройки пояса доходит до чтения, а не подменяется общим."""
    _clock(monkeypatch)
    asked = []

    async def setting(key, default=None):
        asked.append(key)
        return '+0'

    async def body(hours):
        pass

    async def main():
        await mod.round_offset_loop(1.0, 1.0, 'r', body, setting='site_tz')

    monkeypatch.setattr(mod, 'setting_get', setting)
    _run(main())

    assert asked == ['site_tz']


# ————— подставные —————


class _Clock:
    """Монотонные часы со сном: `sleep` не ждёт, а двигает время; события — в лог."""

    def __init__(self, start=0.0):
        self.t = start
        self.events = []

    def monotonic(self):
        return self.t

    async def sleep(self, sec):
        self.events.append(('sleep', sec))
        self.t += sec


def _clock(monkeypatch, start=0.0):
    clock = _Clock(start)
    monkeypatch.setattr(mod, 'time', clock)
    monkeypatch.setattr(mod, 'asyncio', clock)
    return clock


def _run(coro):
    """Гонка без реального ожидания: сон уже подменён, петля событий не нужна."""
    return asyncio.run(coro)


def _body_raise_once(exc=None):
    """Работа, что падает первым заходом и после молча работает."""
    state = {'n': 0}

    async def body():
        state['n'] += 1
        if state['n'] == 1:
            raise exc or RuntimeError('boom')

    return body


def _wire(monkeypatch, deadline, tick, body):
    """Часы + журнал: возвращает список отказов `(текст, исключение)`."""
    _clock(monkeypatch)
    lines = []
    monkeypatch.setattr(mod, 'logger_exception', lambda msg, exc=None, **k: lines.append((msg, exc)))
    _run(mod.round_loop(deadline, tick, 'my_round', body))
    return lines
