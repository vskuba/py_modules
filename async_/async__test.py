"""Тесты `async_`: пауза по флагу и отмена задачи из чужого потока — офлайн.

Ни сети, ни внешних систем: loop — настоящий `asyncio`-loop процесса, потоки —
настоящие `threading`. Проверяется то, что в приложении видно только по зависаниям:
ждущий отпускается ровно по `clear` (а не раньше), флаг взводится в потоке loop,
а не потока вызывающего, отмена доезжает только до задачи, зарегистрированной под
своим именем, а без инициализации любой вызов — тихая пустая операция.
"""
import asyncio
import sys
import threading
from pathlib import Path

import pytest

# pytest подсовывает в sys.path каталог этого файла, и `import async_` спотыкается
# о соседний `async_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import async_.async_ as mod


# ————— вспомогательное —————


class _LoopSpy:
    """Подделка event loop: вместо кручения потока запоминает положенные колбэки."""

    def __init__(self):
        self.calls = []

    def call_soon_threadsafe(self, callback, *args):
        self.calls.append((callback, args))


@pytest.fixture(autouse=True)
def _isolate_module_state(monkeypatch):
    """Каждый тест начинает с неинициализированного модуля и таким же оставляет.

    Состояние (`async_loop`, `waiting_event`, реестр задач) лежит в модульных
    переменных на весь процесс — без уборки тесты травили бы друг друга.
    """
    monkeypatch.setattr(mod, 'async_loop', None)
    monkeypatch.setattr(mod, 'waiting_event', None)
    monkeypatch.setattr(mod, 'async_loop_tasks', {})


# ————— без инициализации —————


def test_without_init_clear_and_cancel_are_silent():
    """Неинициализированный модуль не бросает: обещанные пустые операции."""
    mod.async_waiting_clear()
    mod.async_loop_task_cancel('worker')


def test_without_init_is_active_reports_no_pause():
    """Без `async_loop_init` паузы нет — и отличить это от «паузу не ставили» нельзя."""
    assert mod.async_waiting_is_active() is False


def test_without_init_waiting_start_returns_at_once():
    """Ждать нечего: события ожидания нет — `waiting_start` обязан вернуться, а не висеть."""
    async def scenario():
        await asyncio.wait_for(mod.async_waiting_start(), timeout=1)

    asyncio.run(scenario())


# ————— init и флаг паузы —————


def test_init_stores_loop_and_registers_task_by_name():
    """`init` запоминает loop и кладёт задачу в реестр под именем — им дотягиваются из чужого потока."""
    loop, task = _LoopSpy(), object()
    mod.async_loop_init(loop, task, 'worker')
    assert mod.async_loop is loop
    assert mod.async_loop_tasks == {'worker': task}


def test_init_arms_pause_flag():
    """Флаг после init опущен: `is_active` — True, модуль считает паузу стоящей с самого init."""
    mod.async_loop_init(_LoopSpy(), object(), 'worker')
    assert mod.waiting_event is not None and not mod.waiting_event.is_set()
    assert mod.async_waiting_is_active() is True


def test_reinit_replaces_flag_and_accumulates_registry():
    """Повторный init (⚠ в докстринге): loop заменён, флаг новый и опущен, старый повис незведённым."""
    mod.async_loop_init(_LoopSpy(), 'task-a', 'a')
    old_flag = mod.waiting_event
    mod.async_loop_init(_LoopSpy(), 'task-b', 'b')
    assert list(mod.async_loop_tasks) == ['a', 'b']   # реестр не обнуляется
    assert mod.waiting_event is not old_flag
    assert not old_flag.is_set()                      # ждавший старого флага висит вечно
    assert mod.async_waiting_is_active() is True


# ————— ожидание на живом loop —————


def test_waiter_holds_until_clear_releases_it():
    """Ядро модуля: ждущий стоит, пока его не отпустят, и отпускается ровно по `clear`."""
    async def scenario():
        mod.async_loop_init(asyncio.get_running_loop(), asyncio.current_task(), 'app')
        waiter = asyncio.ensure_future(mod.async_waiting_start())
        await asyncio.sleep(0)
        assert not waiter.done()
        assert mod.async_waiting_is_active() is True
        mod.async_waiting_clear()
        await asyncio.wait_for(waiter, timeout=2)
        assert mod.async_waiting_is_active() is False

    asyncio.run(scenario())


def test_single_clear_releases_every_waiter():
    """⚠ Событие одно на процесс: единственный `clear` отпускает всех ждущих — контракт, а не случайность."""
    async def scenario():
        mod.async_loop_init(asyncio.get_running_loop(), None, 'app')
        waiters = [asyncio.ensure_future(mod.async_waiting_start()) for _ in range(2)]
        await asyncio.sleep(0)
        assert all(not w.done() for w in waiters)
        mod.async_waiting_clear()
        await asyncio.wait_for(asyncio.gather(*waiters), timeout=2)

    asyncio.run(scenario())


def test_pause_can_be_taken_again_after_release():
    """Цикл паузы не одноразовый: после отпускания `waiting_start` снова опускает флаг и встаёт."""
    async def scenario():
        mod.async_loop_init(asyncio.get_running_loop(), None, 'app')
        waiter = asyncio.ensure_future(mod.async_waiting_start())
        await asyncio.sleep(0)
        mod.async_waiting_clear()
        await asyncio.wait_for(waiter, timeout=2)
        assert mod.async_waiting_is_active() is False

        waiter = asyncio.ensure_future(mod.async_waiting_start())
        await asyncio.sleep(0)
        assert not waiter.done()
        assert mod.async_waiting_is_active() is True
        mod.async_waiting_clear()
        await asyncio.wait_for(waiter, timeout=2)

    asyncio.run(scenario())


# ————— сигнал из чужого потока —————


def test_clear_schedules_wake_only_on_loop_thread():
    """`clear` из своего потока сам флаг не взводит: пробуждение кладётся в loop и взводится только там."""
    loop = _LoopSpy()
    mod.async_loop_init(loop, object(), 'worker')
    mod.async_waiting_clear()
    assert mod.async_waiting_is_active() is True      # поток вызова паузу не снял
    assert len(loop.calls) == 1
    callback, args = loop.calls[0]
    callback(*args)                                   # как это сделал бы поток loop
    assert mod.async_waiting_is_active() is False


def test_clear_from_foreign_thread_releases_waiter():
    """Хлеб модуля: loop крутится в одном потоке, сигнал пришёл из другого."""
    async def scenario():
        mod.async_loop_init(asyncio.get_running_loop(), asyncio.current_task(), 'app')
        waiter = asyncio.ensure_future(mod.async_waiting_start())
        await asyncio.sleep(0)
        assert not waiter.done()
        threading.Timer(0.05, mod.async_waiting_clear).start()
        await asyncio.wait_for(waiter, timeout=2)
        assert mod.async_waiting_is_active() is False

    asyncio.run(scenario())


# ————— отмена зарегистрированной задачи —————


def test_cancel_stops_task_registered_under_name():
    """Задача, положенная в реестр, по своему имени снимается — и именно она."""
    async def scenario():
        async def worker():
            await asyncio.sleep(30)

        mod.async_loop_init(asyncio.get_running_loop(), asyncio.ensure_future(worker()), 'worker')
        await asyncio.sleep(0)
        mod.async_loop_task_cancel('worker')
        task = mod.async_loop_tasks['worker']
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

    asyncio.run(scenario())


def test_cancel_from_foreign_thread_reaches_task():
    """Отмена из чужого потока доезжает до задачи через очередь loop."""
    async def scenario():
        async def worker():
            await asyncio.sleep(30)

        task = asyncio.ensure_future(worker())
        mod.async_loop_init(asyncio.get_running_loop(), task, 'worker')
        await asyncio.sleep(0)
        threading.Timer(0.05, mod.async_loop_task_cancel, ('worker',)).start()
        try:
            await asyncio.wait_for(task, timeout=2)
        except asyncio.CancelledError:
            pass
        assert task.cancelled()

    asyncio.run(scenario())


def test_cancel_unknown_task_never_touches_the_loop():
    """Неизвестное имя — тихая пустая операция: ничего не снимается, loop не трогается."""
    loop = _LoopSpy()
    mod.async_loop_init(loop, object(), 'known')
    mod.async_loop_task_cancel('unknown')
    assert loop.calls == []


# ————— закрытый loop (ошибки модуля) —————


@pytest.mark.xfail(strict=True,
                   reason='BUG: async_waiting_clear на закрытом loop бросает '
                          "RuntimeError('Event loop is closed') вместо тихой пустой операции")
def test_clear_after_loop_close_is_silent():
    """Сигналящий поток на заглушении приложения не должен падать из-за того, что loop дожил свой век."""
    loop = asyncio.new_event_loop()
    loop.close()
    mod.async_loop_init(loop, None, 'app')
    mod.async_waiting_clear()


@pytest.mark.xfail(strict=True,
                   reason='BUG: async_loop_task_cancel на закрытом loop бросает тот же '
                          "RuntimeError — тот же корень, что у async_waiting_clear")
def test_cancel_after_loop_close_is_silent():
    class _Task:
        def cancel(self):
            pass

    loop = asyncio.new_event_loop()
    loop.close()
    mod.async_loop_init(loop, _Task(), 'app')
    mod.async_loop_task_cancel('app')
