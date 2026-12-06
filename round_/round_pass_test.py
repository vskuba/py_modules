"""Тесты `round_pass`: скелет захода — шлюз, отметка до дела, отказ единицы. Офлайн.

Слот и часы суток подставлены: проверяется порядок внутри скелета, а не Redis.
Решения, которые тут проверяют: шлюз решает за всех сразу; минуты суток
считаются один раз на заход; отметка ставится до дела своим сроком единицы;
отказ одной единицы по умолчанию роняет обход, а с `keep_going` — только её.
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

import round_.round_pass as mod


# ————— проверка входа —————


def test_key_without_every_is_rejected(monkeypatch):
    """Задан `key` без `every`: срок отметки взять негде — отказ до первого ряда."""
    calls = []
    _wire(monkeypatch, marks=calls)

    with pytest.raises(ValueError, match='key.*every'):
        asyncio.run(mod.round_pass_run([{'id': 1}], work=_work(calls), key='slot:{id}'))

    assert calls == []


# ————— обход и шлюз —————


def test_rows_without_key_return_pairs(monkeypatch):
    """Без слота: ответ — пары `(строка, итог)` по всем строкам, в исходном порядке."""
    calls = []
    _wire(monkeypatch, marks=calls)
    rows = [{'id': 1}, {'id': 2}]

    out = asyncio.run(mod.round_pass_run(rows, work=_work(calls)))

    assert out == [(rows[0], 'did:1'), (rows[1], 'did:2')]
    assert [c for c in calls if c[0] == 'work'] == [('work', rows[0]), ('work', rows[1])]


def test_none_rows_is_empty_pass(monkeypatch):
    """`rows=None` (запрос ничего не вернул) — пустой заход, а не падение."""
    _wire(monkeypatch, marks=[])

    assert asyncio.run(mod.round_pass_run(None, work=_work([]))) == []


def test_gate_filters_without_running_work(monkeypatch):
    """Не прошёл шлюз — единицы нет в ответе вовсе, и дело её не звалось."""
    calls = []
    _wire(monkeypatch, marks=calls)

    async def gate(row, minutes):
        calls.append(('gate', row['id']))
        return row['id'] == 2

    out = asyncio.run(mod.round_pass_run([{'id': 1}, {'id': 2}], work=_work(calls), gate=gate))

    assert [row for row, _ in out] == [{'id': 2}]
    assert ('gate', 1) in calls and ('work', {'id': 1}) not in calls


# ————— минуты суток —————


def test_day_minutes_counted_once_per_pass(monkeypatch):
    """Минуты считались дважды, и на границе суток соседние единицы жили бы в разных днях."""
    marks = []
    stub = _wire(monkeypatch, marks=marks, minutes=601)
    asyncio.run(mod.round_pass_run([{'id': 1}, {'id': 2}], work=_work(marks)))

    assert stub.calls == [0]                 # один расчёт на весь заход
    assert all(m == 601 for m in stub.values)


def test_offset_hours_reach_the_minutes_calc(monkeypatch):
    """Смещение доходит до расчёта суток — шлюз и дело живут местным временем."""
    marks = []
    stub = _wire(monkeypatch, marks=marks, minutes=601)
    asyncio.run(mod.round_pass_run([{'id': 1}], work=_work(marks), offset_hours='+3'))

    assert stub.calls == ['+3']


# ————— слот: отметка до дела —————


def test_mark_is_set_before_the_work_runs(monkeypatch):
    """Отметка — до дела: соседний тик не заведёт второе поверх первого."""
    events = []
    _wire(monkeypatch, marks=events)

    async def work(row, minutes):
        events.append(('work', row['id']))
        return 'ok'

    async def every(unit):
        return 600 * unit

    asyncio.run(mod.round_pass_run([{'id': 1}, {'id': 2}], work=work,
                             key='slot:{id}', every=every, what='letters'))

    assert events == [('mark', 'slot:{id}', 1, 600, 'letters'), ('work', 1),
                      ('mark', 'slot:{id}', 2, 1200, 'letters'), ('work', 2)]


def test_unit_default_and_custom_pick(monkeypatch):
    """Единица: `id` у словаря, сама строка у прочего; `unit_of` — как скажут."""
    marks = []
    _wire(monkeypatch, marks=marks)

    asyncio.run(mod.round_pass_run([{'id': 5}, 7], work=_quiet, key='k:{id}',
                                   every=_every_const))

    assert [m[2] for m in marks] == [5, 7]      # `id` у словаря, строка у прочего
    asyncio.run(mod.round_pass_run([{'site': 'a'}], work=_quiet, key='k:{id}',
                                   every=_every_const, unit_of=lambda row: row['site']))

    assert [m[2] for m in marks][-1] == 'a'     # а с `unit_of` — как скажут


# ————— отказ единицы —————


def test_failure_aborts_pass_by_default(monkeypatch):
    """Умолчание — роняет: отказ у одной обычно значит отказ у всех, зачем собирать ту же ошибку ещё девять раз."""
    calls = []
    _wire(monkeypatch, marks=calls)

    async def work(row, minutes):
        calls.append(('work', row['id']))
        if row['id'] == 1:
            raise RuntimeError('база легла')

    with pytest.raises(RuntimeError, match='база легла'):
        asyncio.run(mod.round_pass_run([{'id': 1}, {'id': 2}], work=work))

    assert ('work', 2) not in calls          # остальные не трогали


def test_keep_going_logs_and_skips_only_that_unit(monkeypatch):
    """`keep_going=True`: отказ — в журнал, обход продолжается, битая единица мимо ответа."""
    events, logs = [], []
    _wire(monkeypatch, marks=events, logs=logs)

    async def work(row, minutes):
        events.append(('work', row['id']))
        if row['id'] == 1:
            raise RuntimeError('вёрстка сменилась')
        return 'ok'

    out = asyncio.run(mod.round_pass_run([{'id': 1}, {'id': 2}], work=work, keep_going=True,
                                  what='cleaning'))

    assert out == [({'id': 2}, 'ok')]
    assert ('work', 2) in events
    assert logs and 'cleaning' in logs[0][0] and 'единица #1' in logs[0][0]


def test_broken_unit_of_names_unit_as_question(monkeypatch):
    """`unit_of` упал на самой строке — журнал всё равно выходит: единица как `?`."""
    logs = []
    _wire(monkeypatch, marks=[], logs=logs)

    def pick(row):
        raise KeyError('id')

    out = asyncio.run(mod.round_pass_run([{'no_id': 1}], work=_work([]), unit_of=pick,
                                  keep_going=True))

    assert out == []
    assert logs and 'единица #?' in logs[0][0]


def test_work_failure_without_what_has_no_stray_space(monkeypatch):
    """Названия занятия нет — в журнале нет и висящего пробела перед запятой."""
    logs = []
    _wire(monkeypatch, marks=[], logs=logs)

    async def work(row, minutes):
        raise ValueError('мелочь')

    asyncio.run(mod.round_pass_run([{'id': 3}], work=work, keep_going=True))

    assert logs and 'заход, единица #3:' in logs[0][0]


def test_gate_failure_honours_keep_going_too(monkeypatch):
    """Отказ шлюза — тоже отказ единицы: с `keep_going` пропускаем её и идём дальше."""
    logs = []
    _wire(monkeypatch, marks=[], logs=logs)

    async def gate(row, minutes):
        raise ConnectionError('шлюз не ответил')

    out = asyncio.run(mod.round_pass_run([{'id': 4}, {'id': 5}], work=_work([]), gate=gate,
                                  keep_going=True))

    assert out == []                      # шлюз не пускает никого — но и не роняет
    assert len(logs) == 2


# ————— подставные —————


class _Stub:
    """`datetime_day_minutes`-подделка: помнит, с какими смещениями звались, и что вернули."""

    def __init__(self, value):
        self.value = value
        self.calls = []
        self.values = []

    def __call__(self, offset=None):
        self.calls.append(offset)
        self.values.append(self.value)
        return self.value


def _wire(monkeypatch, marks, logs=None, minutes=600):
    """Слот — в список событий, журнал — в список строк, сутки — в счётчик."""
    stub = _Stub(minutes)
    monkeypatch.setattr(mod, 'datetime_day_minutes', stub)

    def mark(key, unit=None, every=0, what=''):
        marks.append(('mark', key, unit, every, what))

    monkeypatch.setattr(mod, 'round_slot_mark', mark)
    sink = [] if logs is None else logs
    monkeypatch.setattr(mod, 'logger_exception',
                        lambda msg, exc=None, **kw: sink.append((msg, exc)))
    return stub


def _work(calls):
    async def work(row, minutes):
        calls.append(('work', row))
        return f"did:{row['id']}"

    return work


async def _every_const(unit):
    return 60


async def _quiet(row, minutes):
    return 'ok'
