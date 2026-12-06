"""Тесты `worker_shift`: замок смены, постановка в очередь, продление, сторож — офлайн.

Redis, очередь `rq`, пул MySQL и журнал — поддельные: проверяется живая логика
смены (кто победил в замке, из чего считается потолок задания, что убирается на
любом выходе, когда сторож молчит, а когда поднимает смену), без контейнеров.
"""
import asyncio
from contextlib import suppress
from types import SimpleNamespace

import pytest

import worker_.worker_shift as mod


# ————— подделки —————


class _Redis:
    """Redis-подделка: SET/DELETE/EXISTS для замка — словарь в процессе.

    `fail_set=True` — каждая попытка SET бросает, как недоступный сервер.
    """

    def __init__(self, fail_set=False):
        self.store = {}      # key → (value, ex)
        self.sets = []       # история (key, nx, ex)
        self.deletes = []
        self.fail_set = fail_set

    def set(self, key, value, nx=False, ex=None):
        self.sets.append((key, nx, ex))
        if self.fail_set:
            raise ConnectionError('redis unreachable')
        if nx and key in self.store:
            return None      # живой redis на отказе SET NX возвращает None
        self.store[key] = (value, ex)
        return True

    def delete(self, key):
        self.deletes.append(key)
        self.store.pop(key, None)

    def exists(self, key):
        return 1 if key in self.store else 0


class _Queue:
    """Очередь `rq`-подделка: enqueue помнит доводы и может бросить, как живой брокер."""

    def __init__(self, error=None, job_id='d48a1f0e-77c2'):
        self.error, self.job_id, self.calls = error, job_id, []

    def enqueue(self, job, **kw):
        self.calls.append((job, kw))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(id=self.job_id)


def _wire(monkeypatch, *, fail_set=False):
    """Подменить всё внешнее вокруг модуля; вернуть окружение с журналами и событиями."""
    redis = _Redis(fail_set=fail_set)
    env = SimpleNamespace(redis=redis, logs=[], events=[], closes=[])

    async def close_pool():
        env.closes.append(True)
        env.events.append('close')
        await asyncio.sleep(0)  # отдача циклу: за это время отмена доходит до будильника

    monkeypatch.setattr(mod, 'redis_conn_get', lambda: redis)
    monkeypatch.setattr(mod, 'logger_info', lambda msg, **kw: env.logs.append(msg))
    monkeypatch.setattr(mod, 'logging_init', lambda: env.events.append('logging'))
    monkeypatch.setattr(mod, 'mysql_pool_close', close_pool)
    return env


def _job():  # точка входа смены — сюда её только кладут, не зовут
    pass


# ————— замок: кто победил —————


def test_lock_takes_free_key_and_refuses_busy_one(monkeypatch):
    """Первый SET NX берёт замок, второй — отказ; живёт тот же ключ."""
    env = _wire(monkeypatch)

    assert mod.worker_shift_lock('shift:key') is True
    assert mod.worker_shift_lock('shift:key') is False
    assert env.redis.store['shift:key'][0] == '1'
    # оба вызова — именно NX: без этого второй бы просто перезаписал чужой замок
    assert [nx for _, nx, _ in env.redis.sets] == [True, True]


def test_lock_casts_ttl_to_whole_seconds(monkeypatch):
    """Redis понимает только целые секунды — ttl дробный обязан обрезаться, а не уехать строкой."""
    env = _wire(monkeypatch)

    mod.worker_shift_lock('k', ttl=150.9)

    assert env.redis.sets[0] == ('k', True, 150)


def test_busy_follows_the_lock(monkeypatch):
    """`busy` читает тот же ключ: занят до смены, свободен после уборки."""
    env = _wire(monkeypatch)

    assert mod.worker_shift_busy('k') is False
    mod.worker_shift_lock('k')
    assert mod.worker_shift_busy('k') is True

    mod.worker_shift_unlock('k')
    assert mod.worker_shift_busy('k') is False


def test_unlock_is_harmless_when_repeat(monkeypatch):
    """Повторная уборка без замка — безвредно: `finally` может налететь на уже снятое."""
    env = _wire(monkeypatch)

    mod.worker_shift_unlock('k')
    mod.worker_shift_unlock('k')

    assert env.redis.deletes == ['k', 'k']
    assert mod.worker_shift_busy('k') is False


# ————— постановка в очередь —————


def test_enqueue_places_job_with_limits_from_hold(monkeypatch):
    """Потолок задания = смена + запас; исход живёт result_ttl; замок остаётся занят."""
    env = _wire(monkeypatch)
    queue = _Queue()
    names = []
    monkeypatch.setattr(mod, 'redis_queue_get',
                        lambda name: names.append(name) or queue)

    job_id = mod.worker_shift_enqueue(_job, queue='shifts', key='k', what='dating',
                                      hold=3600, result_ttl=90.5)

    assert job_id == queue.job_id
    assert names == ['shifts']
    [placed] = queue.calls
    assert placed[0] is _job
    assert placed[1]['job_timeout'] == 3600 + mod.WORKER_SHIFT_JOB_EXTRA_SEC
    assert placed[1]['result_ttl'] == placed[1]['failure_ttl'] == 90
    assert mod.worker_shift_busy('k') is True  # замок держит смена, не enqueue
    assert any('смена поставлена в очередь' in m and 'd48a1f0e' in m for m in env.logs)


def test_enqueue_default_limits_follow_declared_constants(monkeypatch):
    """Умолчания взяты из констант модуля: смена + запас, а не потолок `rq` (180 с)."""
    env = _wire(monkeypatch)
    queue = _Queue()
    monkeypatch.setattr(mod, 'redis_queue_get', lambda name: queue)

    mod.worker_shift_enqueue(_job, queue='q', key='k', what='t')

    [(_, kw)] = queue.calls
    assert kw['job_timeout'] == mod.WORKER_SHIFT_HOLD_SEC + mod.WORKER_SHIFT_JOB_EXTRA_SEC
    assert kw['result_ttl'] == kw['failure_ttl'] == mod.WORKER_SHIFT_RESULT_TTL


def test_enqueue_is_noop_when_shift_busy(monkeypatch):
    """Смена уже идёт — повторный вызов не вторая смена, а бездействие: ни задания, ни шума."""
    env = _wire(monkeypatch)
    queue = _Queue()
    monkeypatch.setattr(mod, 'redis_queue_get', lambda name: queue)
    mod.worker_shift_lock('k')

    assert mod.worker_shift_enqueue(_job, queue='q', key='k', what='t') is None
    assert queue.calls == []
    assert mod.worker_shift_busy('k') is True  # живой замок никто не тронул


def test_enqueue_releases_lock_when_queue_rejects(monkeypatch):
    """Брокер отказал — замок снимается и ошибка идёт наружу: иначе работа заперта, а задания нет."""
    env = _wire(monkeypatch)
    queue = _Queue(error=ConnectionError('redis down'))
    monkeypatch.setattr(mod, 'redis_queue_get', lambda name: queue)

    with pytest.raises(ConnectionError, match='redis down'):
        mod.worker_shift_enqueue(_job, queue='q', key='k', what='t')

    assert mod.worker_shift_busy('k') is False


# ————— смена целиком —————


def test_run_returns_work_result_as_string_and_cleans_up(monkeypatch):
    """Удачная смена: результат строкой для журнала `rq`, замок снят, пул закрыт, журнал поднят."""
    env = _wire(monkeypatch)
    holds = []

    async def work(hold):
        holds.append(hold)
        env.events.append('work')
        return {'installed': True}

    async def scenario():
        return await mod.worker_shift_run(work, key='k', what='t', hold=3600)

    done = asyncio.run(scenario())

    assert done == str({'installed': True})
    assert holds == [3600]
    assert 'k' not in env.redis.store and env.redis.deletes == ['k']
    assert env.closes == [True]
    # порядок: инфраструктура до работы, уборка после
    assert [e for e in env.events if e in ('logging', 'work')] == ['logging', 'work']
    assert env.events[-1] == 'close'


def test_run_failed_shift_frees_key_but_leaves_next_to_keeper(monkeypatch):
    """⚠⚠ Сорвавшаяся смена убирает за собой, но следующую НЕ ставит — иначе круг падений."""
    env = _wire(monkeypatch)
    again_calls = []

    async def work(hold):
        raise RuntimeError('work crashed')

    async def scenario():
        return await mod.worker_shift_run(work, key='k', what='t', again=lambda: again_calls.append(1))

    with pytest.raises(RuntimeError, match='work crashed'):
        asyncio.run(scenario())

    assert env.redis.deletes == ['k'] and 'k' not in env.redis.store
    assert env.closes == [True]
    assert again_calls == []


def test_run_success_schedules_next_shift_after_cleanup(monkeypatch):
    """⚠⚠ Следующая смена ставится ПОСЛЕ всей уборки, а не внутри `finally`."""
    env = _wire(monkeypatch)
    snapshots = []

    async def work(hold):
        return 'ok'

    def again():
        snapshots.append((list(env.redis.deletes), list(env.closes)))

    async def scenario():
        return await mod.worker_shift_run(work, key='k', what='t', again=again)

    assert asyncio.run(scenario()) == 'ok'
    assert snapshots == [(['k'], [True])]  # к моменту постановки замок снят, пул закрыт


def test_run_cancels_beater_when_shift_ends(monkeypatch):
    """Смена кончилась — будильник обязан быть снят, а не остаться продлевать мёртвый ключ."""
    env = _wire(monkeypatch)
    started, cancelled = [], []

    async def fake_beat(key, what, ttl=None, every=None):
        started.append(key)
        try:
            while True:
                await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def work(hold):
        await asyncio.sleep(0)  # живая смена всегда отдаёт цикл: будильник успевает стартовать
        return 'ok'

    monkeypatch.setattr(mod, 'worker_shift_beat', fake_beat)

    async def scenario():
        return await mod.worker_shift_run(work, key='k', what='t')

    asyncio.run(scenario())

    assert started == ['k']
    assert cancelled == [True]


# ————— продление замка —————


def test_beat_extends_lock_until_cancelled(monkeypatch):
    """Будильник продлевает тот же ключ без NX и живёт, пока его не отменят."""
    env = _wire(monkeypatch)

    async def scenario():
        task = asyncio.ensure_future(mod.worker_shift_beat('k', 't', ttl=40, every=0.005))
        await asyncio.sleep(0.08)
        assert not task.done()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    # одна пропущенная отметка не должна отпирать работу: отметок заведомо несколько
    assert len(env.redis.sets) >= 3
    assert all((key, nx, ex) == ('k', False, 40) for key, nx, ex in env.redis.sets)


def test_beat_survives_redis_failure_and_notes_it(monkeypatch):
    """⚠ Сбой Redis не роняет смену: продление молча пробует дальше, смена идёт без ключа."""
    env = _wire(monkeypatch, fail_set=True)

    async def scenario():
        task = asyncio.ensure_future(mod.worker_shift_beat('k', 't', every=0.005))
        await asyncio.sleep(0.05)
        attempts = len(env.redis.sets)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        return attempts

    attempts = asyncio.run(scenario())

    assert attempts >= 2  # после первой неудачи цикл не умер
    assert any('ключ смены не продлился' in m for m in env.logs)


# ————— сторож —————


def test_keep_raises_shift_immediately_and_stop_dismisses_it(monkeypatch):
    """При старте смену ставят сразу, не дожидаясь шага; снятый сторож — отменённая задача."""
    env = _wire(monkeypatch)
    calls = []

    def enqueue():
        calls.append(1)
        return 'job-1'

    async def scenario():
        task = mod.worker_shift_keep(enqueue, 't', step=10)  # шаг огромный — только стартовый вызов
        assert len(calls) == 1
        assert not task.done()
        mod.worker_shift_keep_stop(task)
        with suppress(asyncio.CancelledError):
            await task
        return task

    task = asyncio.run(scenario())

    assert task.cancelled()
    assert any('смена поднята при старте' in m for m in env.logs)


def test_keep_stays_quiet_while_shift_alive(monkeypatch):
    """Живая смена — молчание: enqueue зовётся вслепую каждый шаг, журнал не тонет."""
    env = _wire(monkeypatch)
    calls = []

    def enqueue():  # как живой worker_shift_enqueue при занятом замке
        calls.append(1)
        return None

    async def scenario():
        task = mod.worker_shift_keep(enqueue, 't', step=0.005)
        await asyncio.sleep(0.05)
        mod.worker_shift_keep_stop(task)
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert len(calls) >= 2  # сторож заглядывал, а не уснул
    assert env.logs == []   # ни одной строки на живой смене


def test_keep_restores_shift_when_previous_died(monkeypatch):
    """Суть сторожа: смена пропала — в пределах пары шагов она поднята заново и названа."""
    env = _wire(monkeypatch)
    mod.worker_shift_lock('k')  # при старте смена жива

    def enqueue():
        if mod.worker_shift_busy('k'):
            return None
        mod.worker_shift_lock('k')
        return 'job-2'

    async def scenario():
        task = mod.worker_shift_keep(enqueue, 't', step=0.005)
        await asyncio.sleep(0.03)
        env.redis.delete('k')   # воркер умер — ключ истёк, сторож этого не видит напрямую
        await asyncio.sleep(0.05)
        mod.worker_shift_keep_stop(task)
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert mod.worker_shift_busy('k') is True
    assert any('смена поднята заново' in m for m in env.logs)


def test_keep_survives_enqueue_crash_and_keeps_trying(monkeypatch):
    """⚠ Исключение в фоновой задаче утонуло бы бесследно — сторож обязан его проглотить и жить."""
    env = _wire(monkeypatch)
    state = {'n': 0}

    def enqueue():
        state['n'] += 1
        if state['n'] == 1:
            raise ConnectionError('redis down')
        return None

    async def scenario():
        task = mod.worker_shift_keep(enqueue, 't', step=0.005)
        await asyncio.sleep(0.05)
        assert not task.done()
        mod.worker_shift_keep_stop(task)
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert state['n'] >= 2  # после срыва сторож продолжил заглядывать
    assert any('смену поставить не вышло' in m for m in env.logs)


def test_keep_stop_tolerates_none_and_finished_task(monkeypatch):
    """Снять нечего или уже снято — безвредно: звать-то будут на остановке сервера."""
    mod.worker_shift_keep_stop(None)

    async def scenario():
        task = asyncio.ensure_future(asyncio.sleep(0))
        await task
        mod.worker_shift_keep_stop(task)
        return task

    task = asyncio.run(scenario())

    assert task.done() and not task.cancelled()


# ————— константы: заявленные соотношения —————


def test_constants_hold_documented_relations():
    """Продлеваем заметно чаще, чем замок гаснет; сторож — чаще срока замка."""
    assert mod.WORKER_SHIFT_BEAT * 2 < mod.WORKER_SHIFT_LOCK_TTL
    assert mod.WORKER_SHIFT_KEEP_STEP < mod.WORKER_SHIFT_LOCK_TTL
    assert mod.WORKER_SHIFT_JOB_EXTRA_SEC > 0
    assert mod.WORKER_SHIFT_HOLD_SEC > mod.WORKER_SHIFT_LOCK_TTL
