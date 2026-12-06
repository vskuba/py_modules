"""`redis_queue_test`: кэш очередей RQ — одно имя один объект, заводится по спросу (без Redis).

Redis не поднимается: `Queue` из rq — обёртка над именем и соединением, конструктор сокета
не открывает (последний тест это проверяет страховкой). Смотрим на то, что в живом воркере
видно только по задвоению задач и по поехавшему соединению: повторный `init` очередь не
пересоздаёт, а `get` за уже заведённое имя соединение не переспрашивает.
"""
import socket
import sys
from pathlib import Path

from rq import Queue

# pytest подсовывает в sys.path каталог этого файла, и `import redis_` спотыкается
# о соседний `redis_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import redis_.redis_queue as mod
from redis_.redis_queue import redis_queue_get, redis_queue_get_all, redis_queue_init


# ————— заведение списком —————


def test_redis_queue_init_creates_queue_per_name(monkeypatch):
    """`init` заводит обёртку на каждое имя; соединение — одно на все очереди."""
    conns = _wire(monkeypatch)
    cache = redis_queue_init(['emails', 'sms'])

    assert sorted(cache) == ['emails', 'sms']
    assert [cache['emails'].name, cache['sms'].name] == ['emails', 'sms']
    assert cache['emails'].connection is cache['sms'].connection is conns[0]


def test_redis_queue_init_keeps_queue_created_earlier(monkeypatch):
    """Старт приложения прошёл дважды: существующая очередь не пересоздаётся, объект тот же."""
    _wire(monkeypatch)
    first = redis_queue_init(['emails'])['emails']
    assert redis_queue_init(['emails'])['emails'] is first


def test_redis_queue_init_returns_whole_cache_not_a_copy(monkeypatch):
    """`init` отдаёт весь кэш процесса — те же самые словари, что и `get_all`."""
    _wire(monkeypatch)
    assert redis_queue_init(['a']) is redis_queue_get_all() is redis_queue_get_all()


# ————— ленивое заведение по одному имени —————


def test_redis_queue_get_creates_queue_on_first_demand_only(monkeypatch):
    """`queue_init` не обязателен: `get` заводит очередь сам и ровно один раз на имя."""
    conns = _wire(monkeypatch)
    queue = redis_queue_get('emails')

    assert isinstance(queue, Queue) and queue.name == 'emails'
    assert queue.connection is conns[0]
    assert redis_queue_get('emails') is queue
    assert len(conns) == 1  # за готовой очередью соединение не ходят

    redis_queue_get('sms')
    assert len(conns) == 2  # новое имя — одно новое обращение за соединением


def test_redis_queue_get_all_shows_what_init_missed(monkeypatch):
    """Диагностика видит и то, что `init` не заводил: очередь, о которую просто спросили."""
    _wire(monkeypatch)
    redis_queue_init(['a'])
    redis_queue_get('later')

    assert sorted(redis_queue_get_all()) == ['a', 'later']


def test_redis_queue_init_empty_list_keeps_cache(monkeypatch):
    """Пустой список очередей — не ошибка: кэш остаётся таким, каким был."""
    _wire(monkeypatch)
    redis_queue_init(['a'])

    assert sorted(redis_queue_init([])) == ['a']


def test_redis_queue_setup_opens_no_socket(monkeypatch):
    """Страховка офлайна: обёртка `Queue` сокета не открывает — имя очереди безопасно любое."""
    _wire(monkeypatch)
    _no_sockets(monkeypatch)

    assert redis_queue_init(['emails'])['emails'] is not None


# ————— помощники —————


def _wire(monkeypatch):
    """Кэш очередей с нуля и соединение-подделка; возвращает список обращений за ним."""
    monkeypatch.setattr(mod, '_redis_queues_cache', {})
    conn = _Conn()
    conns = []

    def fake_conn_get():
        conns.append(conn)
        return conn

    monkeypatch.setattr(mod, 'redis_conn_get', fake_conn_get)

    return conns


def _no_sockets(monkeypatch):
    """Любой выход в сеть в этом тесте — сразу ошибка, а не тихий запрос к живому серверу."""
    def _boom(*_args, **_kwargs):
        raise AssertionError('тест полез в сеть')

    monkeypatch.setattr(socket, 'socket', _boom)
    monkeypatch.setattr(socket, 'create_connection', _boom)


class _Conn:
    """Место соединения: у очередей обязано быть то же самое, что отдал `redis_conn_get`."""
