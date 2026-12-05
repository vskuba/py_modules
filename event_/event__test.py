"""Тесты `event_`: подписка, рассылка, изоляция типов и ошибки обработчиков — офлайн.

Ни сети, ни живых подписок между тестами: реестр подменён пустым, обработчики —
корутины, пишущие в локальный список. Проверяется реальная логика: кто куда подписан,
что прилетает в `Event`, что делает ошибка обработчика.
"""
import asyncio
import sys
from collections import defaultdict
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import event_` спотыкается
# о соседний `event_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import event_.event_ as event_mod
from event_.event_ import Event, event_emit, event_subscribe


# ————— подписка и рассылка —————

def test_handler_receives_event_type_and_payload():
    """Подписанный обработчик получает `Event` с тем же типом и тем же payload."""
    seen, handler = _sink()
    event_subscribe('file.saved', handler)

    async def main():
        event_emit('file.saved', {'path': '/tmp/x'})
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert [(e.type, e.payload) for e in seen] == [('file.saved', {'path': '/tmp/x'})]


def test_payload_omitted_becomes_empty_dict():
    """`payload=None` — в событии пустой словарь, а не None: обработчик читает `.payload` без проверки."""
    seen, handler = _sink()
    event_subscribe('tick', handler)

    async def main():
        event_emit('tick')
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert seen[0].payload == {}


def test_event_payload_not_shared_between_instances():
    """Свежий `dict` на каждый `Event`: правка payload одного события не видна в другом."""
    first = Event(type='a')
    first.payload['k'] = 1
    assert Event(type='b').payload == {}


def test_only_matching_type_fires():
    """Событие уходит только подписчикам своего типа; чужой молчит, свой получает верный `type`."""
    seen_a, handler_a = _sink()
    seen_b, handler_b = _sink()
    event_subscribe('a', handler_a)
    event_subscribe('b', handler_b)

    async def main():
        event_emit('a')
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert len(seen_a) == 1 and seen_a[0].type == 'a'
    assert seen_b == []


def test_emit_without_subscribers_is_noop_even_outside_loop():
    """Типа нет ни у кого — пустая операция; без работающего loop тоже не падает (create_task не зовётся)."""
    seen, handler = _sink()
    event_subscribe('other', handler)
    event_emit('nobody')  # вне asyncio.run: create_task не зовётся, working loop и не нужен
    assert seen == []


@pytest.mark.filterwarnings("ignore:coroutine '_event_handler_run' was never awaited:RuntimeWarning")
def test_emit_with_subscribers_outside_loop_raises():
    """С подписчиками из синхронного кода вне loop вызов обязан упасть — контракт докстринга про работающий loop."""
    _, handler = _sink()
    event_subscribe('sync.probe', handler)
    with pytest.raises(RuntimeError):
        event_emit('sync.probe')


def test_duplicate_subscribe_fires_same_handler_twice():
    """Отписки нет: второй `event_subscribe` тем же обработчиком — событие приходит дважды."""
    seen, handler = _sink()
    event_subscribe('dup', handler)
    event_subscribe('dup', handler)

    async def main():
        event_emit('dup', {'n': 1})
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert [e.payload for e in seen] == [{'n': 1}, {'n': 1}]


def test_handlers_run_in_subscription_order():
    """Подписчики одного типа отрабатывают в порядке подписки."""
    marks = []

    async def first(event):
        marks.append('first')

    async def second(event):
        marks.append('second')

    event_subscribe('ordered', first)
    event_subscribe('ordered', second)

    async def main():
        event_emit('ordered')
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert marks == ['first', 'second']


def test_two_emits_deliver_two_events_in_order():
    """Каждый `event_emit` — своё событие с своим payload; порядок доставки сохранён."""
    seen, handler = _sink()
    event_subscribe('seq', handler)

    async def main():
        event_emit('seq', {'n': 1})
        event_emit('seq', {'n': 2})
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert [e.payload for e in seen] == [{'n': 1}, {'n': 2}]


# ————— ошибки обработчиков —————

def test_handler_error_is_logged_and_neighbour_still_runs(monkeypatch):
    """Исключение обработчика не улетает в звонящего и не глушит соседей: оно записано в журнал с типом события и стеком."""
    lines: list[str] = []
    monkeypatch.setattr(event_mod, 'logger_info', lambda msg, **kw: lines.append(msg))
    seen, good = _sink()
    event_subscribe('boom', _boom())
    event_subscribe('boom', good)

    async def main():
        event_emit('boom', {'n': 7})  # не бросает — ошибка только в журнале
        await asyncio.sleep(0.01)

    asyncio.run(main())
    assert [e.payload for e in seen] == [{'n': 7}]
    assert len(lines) == 1
    assert "'boom'" in lines[0] and 'bad handler' in lines[0]
    assert 'ValueError' in lines[0]  # в журнал лёг полный стек


def test_handler_run_awaits_handler_to_completion():
    """Приватная обёртка дожидает корутину до конца — не fire-and-forget на первом await."""
    marks: list[str] = []

    async def sleepy(event: Event):
        await asyncio.sleep(0.01)
        marks.append(event.type)

    asyncio.run(event_mod._event_handler_run(sleepy, Event(type='t')))
    assert marks == ['t']


def test_handler_run_swallows_and_logs_failure(monkeypatch):
    """Прямой вызов обёртки: ошибка обработчика не пробивается наружу, журнал её видит."""
    lines: list[str] = []
    monkeypatch.setattr(event_mod, 'logger_info', lambda msg, **kw: lines.append(msg))
    asyncio.run(event_mod._event_handler_run(_boom(), Event(type='crash')))
    assert lines and "'crash'" in lines[0] and 'ValueError' in lines[0]


# ————— подставные —————

@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch):
    """Реестр подписок пуст на каждый тест: модульное состояние не течёт между тестами."""
    monkeypatch.setattr(event_mod, '_subscribers', defaultdict(list))


def _sink():
    """Подставной обработчик: `(список событий, корутинный handler)`."""
    seen: list[Event] = []

    async def handler(event: Event):
        seen.append(event)

    return seen, handler


def _boom():
    """Обработчик-падение: кидает `ValueError` на каждом событии."""
    async def handler(event: Event):
        raise ValueError('bad handler')

    return handler
