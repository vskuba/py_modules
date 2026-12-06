"""`thread__test`: `thread_with_callback` — результат и ошибка через `context.after`, офлайн.

Стратегия: не мокаем ни threading, ни asyncio — в модуле всё настоящее, демон-поток, а
единственное наблюдаемое — вызов `context.after(delay, fn)`, передача в UI-поток Tk.
Контекст-подделка записывает вызовы, а исполнение оставляет тесту; воркер держим на
гейте, пока не успеем его увидеть и join'нуть — к моменту проверок finally потока
гарантированно отработал, без единого «.waitFor на авось».
"""
import asyncio
import sys
import threading
import time
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import thread_` спотыкается
# о соседний `thread_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thread_.thread_ import thread_with_callback


class _Ctx:
    """Окно Tk-подделка: записывает вызовы after(), но не исполняет их — момент за тестом."""

    def __init__(self):
        self.calls = []

    def after(self, delay, func):
        self.calls.append((delay, func))


def _events():
    return {'started': threading.Event(), 'gate': threading.Event()}


async def _await_event(event):
    while not event.is_set():
        await asyncio.sleep(0.002)


def _gated_coro(events, result='payload', error=None):
    """Корутина: доложить о старте, сидеть на гейте, вернуть `result` или поднять `error`."""

    async def init_func():
        events['started'].set()
        await _await_event(events['gate'])
        if error is not None:
            raise error
        return result

    return init_func


def _worker_since(before):
    """Поток-воркер, появившийся после снимка (обязан быть жив: корутина держится на гейте)."""
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        for t in threading.enumerate():
            if t.ident not in before and t.name.startswith('Thread-'):
                return t
        time.sleep(0.002)
    raise AssertionError('поток-воркер не виден в threading.enumerate')


def _finish(events, before):
    """Пропустить гейт и дождаться конца: после этого finally воркера точно отработал."""
    events['gate'].set()
    worker = _worker_since(before)
    worker.join(5.0)
    assert not worker.is_alive(), 'воркер не завершился'


def _delivered(ctx, got):
    """Коллбэк пришёл ровно один раз с задержкой 100; исполнить руками — вернуть принятое."""
    assert [(d, callable(f)) for d, f in ctx.calls] == [(100, True)]
    ctx.calls[0][1]()
    assert len(got) == 1
    return got[0]


# ————— успех —————


def test_result_reaches_callback_through_context_after():
    """Результат корутины приходит в коллбэк через `after(100, ...)` ровно один раз."""
    events, ctx, got = _events(), _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    assert thread_with_callback(_gated_coro(events), got.append, ctx) is None
    assert events['started'].wait(5), 'корутина так и не начала исполняться'
    _finish(events, before)
    assert _delivered(ctx, got) == 'payload'


def test_none_result_still_reaches_callback():
    """Корутина ничего не вернула — в коллбэк None, а не тишина."""
    events, ctx, got = _events(), _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(_gated_coro(events, result=None), got.append, ctx)
    assert events['started'].wait(5)
    _finish(events, before)
    assert _delivered(ctx, got) is None


# ————— ошибки —————


def test_error_reaches_callback_as_object_and_is_printed(capsys):
    """Исключение не улетает наружу, а приезжает объектом в коллбэк и печатается в stdout."""
    events, ctx, got = _events(), _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(_gated_coro(events, error=ValueError('boom')), got.append, ctx)
    assert events['started'].wait(5)
    _finish(events, before)
    result = _delivered(ctx, got)
    assert isinstance(result, ValueError) and result.args == ('boom',)
    out = capsys.readouterr().out
    assert '❌' in out and 'boom' in out


def test_bad_init_func_arrives_as_error_object():
    """init_func не корутина, и init_func с синхронным броском — в коллбэк ошибка объектом."""

    def not_coro():  # вернёт не awaitable — asyncio.run поднимет TypeError
        events['started'].set()
        while not events['gate'].is_set():
            time.sleep(0.002)
        return 5

    events, ctx, got = _events(), _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(not_coro, got.append, ctx)
    assert events['started'].wait(5)
    _finish(events, before)
    assert isinstance(_delivered(ctx, got), TypeError)

    def sync_boom():  # бросок на месте вызова init_func() — тоже в try
        events['started'].set()
        while not events['gate'].is_set():
            time.sleep(0.002)
        raise RuntimeError('sync-boom')

    events, ctx, got = _events(), _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(sync_boom, got.append, ctx)
    assert events['started'].wait(5)
    _finish(events, before)
    assert isinstance(_delivered(ctx, got), RuntimeError)


# ————— контекст —————


def test_result_without_context_is_lost_silently():
    """Контекста нет — коллбэк не зовём, воркер не падает, функция отдаёт None сразу."""
    events, got = _events(), []
    before = {t.ident for t in threading.enumerate()}
    assert thread_with_callback(_gated_coro(events), got.append, None) is None
    assert events['started'].wait(5)
    _finish(events, before)
    assert got == []


def test_context_without_after_method_does_not_crash_worker(capsys):
    """Контекст без метода `after` — результат теряется, воркер не осыпается трейсбеком."""
    events, got = _events(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(_gated_coro(events), got.append, object())
    assert events['started'].wait(5)
    _finish(events, before)
    assert got == []
    assert 'Traceback' not in capsys.readouterr().err


# ————— свойства потока —————


def test_call_returns_before_coroutine_finishes():
    """Управление возвращается сразу: при полсекундной корутине вызов — доли секунды."""

    async def slow_coro():
        await asyncio.sleep(0.4)
        return 'payload'

    ctx, got = _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    t0 = time.monotonic()
    thread_with_callback(slow_coro, got.append, ctx)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.3, f'функция ждала результат ({elapsed:.2f} с)'
    assert ctx.calls == [] and got == []
    worker = _worker_since(before)
    worker.join(5.0)
    assert _delivered(ctx, got) == 'payload'


def test_worker_thread_is_daemon():
    """Поток демонический: процесс не будет ждать его при завершении (контракт докстринга)."""
    events = _events()
    ctx, got = _Ctx(), []
    before = {t.ident for t in threading.enumerate()}
    thread_with_callback(_gated_coro(events), got.append, ctx)
    assert events['started'].wait(5)
    worker = _worker_since(before)
    assert worker.daemon is True
    _finish(events, before)
    assert _delivered(ctx, got) == 'payload'
