"""Тесты реестра очередей `queue_`: заведение, ленивый спрос, живой реестр — офлайн.

Модуль держит словарь «имя → queue.Queue» в переменной процесса, поэтому каждый
тест изолирован снапшотом реестра: что натестировали — то и убрали, соседей по
процессу (например `ai_thread`) не закоцаем.
"""
import queue
import sys
import threading
from pathlib import Path

import pytest

# pytest подсовывает в sys.path каталог этого файла, и `import queue_` спотыкается
# о соседний `queue_.py`; разворачиваем пути так же, как `mysql__test`.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from queue_.queue_ import queue_get, queue_get_all, queue_init


@pytest.fixture(autouse=True)
def _registry_isolated():
    """Реестр на время теста — чистый, после теста — как был: глобальное состояние не течёт."""
    registry = queue_get_all()
    saved = dict(registry)
    registry.clear()
    yield
    registry.clear()
    registry.update(saved)


# ————— queue_init —————

def test_queue_init_creates_every_named_queue():
    """Список имён на старте — в реестре по настоящей очереди под каждое имя."""
    registry = queue_init(['inbox', 'outbox'])
    assert set(registry) == {'inbox', 'outbox'}
    assert all(isinstance(q, queue.Queue) for q in registry.values())
    registry['inbox'].put('item')
    assert registry['inbox'].get_nowait() == 'item'


def test_queue_init_keeps_existing_queue_and_pending_items():
    """Повторный init на живом имени — не пересоздание: та же очередь, её очередь встанет в хвост."""
    inbox = queue_get('inbox')
    inbox.put('pending')
    queue_init(['inbox', 'fresh'])
    assert queue_get('inbox') is inbox
    assert inbox.get_nowait() == 'pending'


def test_queue_init_returns_whole_registry():
    """init отдаёт весь реестр — и заведённые прежде через queue_get тоже."""
    queue_get('earlier')
    registry = queue_init(['newcomer'])
    assert set(registry) == {'earlier', 'newcomer'}
    assert registry is queue_get_all()


def test_queue_init_empty_list_changes_nothing():
    """Пустой список — реестр не тронут, новых имён не появилось."""
    queue_get('keeper')
    registry = queue_init([])
    assert set(registry) == {'keeper'}


def test_queue_init_repeated_name_creates_one_queue():
    """Дубль имени в одном списке — одна очередь, а не вторая поверх."""
    registry = queue_init(['dup', 'dup'])
    assert set(registry) == {'dup'}
    first = registry['dup']
    assert queue_init(['dup'])['dup'] is first


# ————— queue_get —————

def test_queue_get_creates_queue_on_first_demand():
    """queue_get без init: имя появляется в реестре ровно после первого спроса."""
    assert queue_get_all() == {}
    q = queue_get('lazy')
    assert set(queue_get_all()) == {'lazy'}
    assert queue_get_all()['lazy'] is q


def test_queue_get_repeats_same_object_for_same_name():
    """Второй спрос того же имени — тот же объект, а не пустая очередь заново."""
    first = queue_get('stable')
    first.put('kept')
    second = queue_get('stable')
    assert second is first
    assert second.get_nowait() == 'kept'


def test_queue_init_and_queue_get_share_one_object_per_name():
    """Имя, заведённое init и спрашиваемое get, — один объект на весь процесс."""
    from_init = queue_init(['shared'])['shared']
    assert queue_get('shared') is from_init


# ————— реестр целиком —————

def test_queue_get_all_returns_live_registry():
    """get_all — сам словарь, а не копия: запись в него становится реестром (контракт из докстринга)."""
    registry = queue_get_all()
    registry['injected'] = queue.Queue()
    assert queue_get('injected') is registry['injected']
    assert queue_get_all() is registry


# ————— очереди рабочие, а не заглушки —————

def test_queue_roundtrip_keeps_fifo_order():
    """Через реестр проходит порядок: что первым положили, то первым и вышел."""
    q = queue_get('ordered')
    q.put('first')
    q.put('second')
    assert q.get_nowait() == 'first'
    assert q.get_nowait() == 'second'


def test_queue_get_nowait_raises_empty_when_idle():
    """Пустая очередь из реестра — стандартный queue.Empty, без блокировки."""
    q = queue_get('idle')
    with pytest.raises(queue.Empty):
        q.get_nowait()


def test_registry_queue_delivers_to_another_thread():
    """Очередь из реестра общая на процесс: положенная через queue_get, выходит в другом потоке."""
    q = queue_get('worker_box')
    received: list[str] = []

    def _consumer():
        received.append(q.get(timeout=2))

    thread = threading.Thread(target=_consumer)
    thread.start()
    queue_get('worker_box').put('payload')
    thread.join(timeout=2)
    assert received == ['payload']
