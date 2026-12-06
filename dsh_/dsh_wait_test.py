"""Тесты `dsh_wait`: метка «ждём ответ» снимается любым забором ответа, ждуны не копятся.

`DSH_HOME` — в `tmp_path`, `~/.dsh` не трогаем; хост DSH не нужен.
"""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from dsh_ import dsh_board, dsh_board_cli, dsh_fanout_log, dsh_saving, dsh_session, dsh_wait
from dsh_.dsh_api import DshApiUnreachable
from dsh_.dsh_board_cli import dsh_board_cli_main


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('DSH_HOME', str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _silent_host(monkeypatch):
    """Хост подставной и молчаливый: доски нет, карточек нет, сети нет.

    Мёртвых карточек ждун в такой пустоте не находит ни у какой метки — старые тесты
    заглушка не меняет; нужная доска ставится самим тестом поверх этой заглушки.
    ⚠ `dsh_board` связал `dsh_session_*` своими именами на импорте — правим и там, и там.
    """
    monkeypatch.setattr(dsh_board, 'dsh_board_state', lambda session='', **kw: {})
    monkeypatch.setattr(dsh_session, 'dsh_session_list', lambda **kw: [])
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [])
    monkeypatch.setattr(dsh_session, 'dsh_session_history', lambda session, span=2, **kw: [])
    monkeypatch.setattr(dsh_board, 'dsh_session_history', lambda session, span=2, **kw: [])


def test_inbox_take_drops_wait_mark(home):
    """Ответ забрал не ждун (`answer`, `inbox --take`) — метка снята, ждун не висит 12 ч."""
    dsh_wait.dsh_wait_expect('continuous-aaa', owner='orch-1')
    assert dsh_wait.dsh_wait_pending('orch-1') == ['continuous-aaa']

    dsh_board.dsh_board_inbox_take('continuous-aaa-g2', 3)

    assert dsh_wait.dsh_wait_pending('orch-1') == []


def test_wait_run_exits_when_answer_was_taken_elsewhere(home, monkeypatch):
    """Чужой забор ответа не держит ждуна: меток нет — он выходит сразу и будит оркестратора."""
    dsh_wait.dsh_wait_expect('continuous-bbb', owner='orch-2')
    dsh_board.dsh_board_inbox_take('continuous-bbb', 1)
    monkeypatch.setattr(dsh_wait, 'dsh_wait_answered', lambda *a, **k: [])

    started = time.time()
    taken = dsh_wait.dsh_wait_run('orch-2', str(home / 'out'), timeout=60)

    assert taken == [] and time.time() - started < 5
    assert not os.path.exists(dsh_wait._waiter_path('orch-2'))


def test_expired_marks_are_pruned_on_next_edit(home):
    """Метки старше `DSH_WAIT_MAX_AGE` из файла уходят, а не копятся сутками."""
    path = home / dsh_wait.DSH_WAIT_FILE
    path.write_text(json.dumps({
        'continuous-old': {'owner': 'x', 'at': time.time() - dsh_wait.DSH_WAIT_MAX_AGE - 60},
        'continuous-bad': 'not-a-row',
    }))

    dsh_wait.dsh_wait_expect('continuous-new', owner='orch-3')

    assert set(json.loads(path.read_text())) == {'continuous-new'}


def test_new_waiter_replaces_previous_waiter_of_same_session(home):
    """Второй ждун сессии гасит первого: будить первому уже некого."""
    old = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'dsh-board', 'wait'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-4'))).write_text(str(old.pid))

        dsh_wait._waiter_replace('orch-4')

        assert old.wait(timeout=5) != 0
    finally:
        old.kill()


def test_waiter_replace_spares_foreign_process_with_reused_pid(home):
    """pid из файла достался чужому процессу — его не трогаем."""
    other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-5'))).write_text(str(other.pid))

        dsh_wait._waiter_replace('orch-5')

        time.sleep(0.3)
        assert other.poll() is None
    finally:
        other.kill()


# ─── ожидание названной карточки ───

def _answered_only(want):
    """Подмена «есть ли ответ»: отвечает только карточка `continuous-fast`, и то не всякий раз."""
    def answered(sessions, **_kw):
        return [{'session': 'continuous-fast', 'title': 'быстрая', 'turns': 2}] \
            if 'continuous-fast' in sessions else []
    return answered


def test_wait_of_named_card_exits_before_the_slow_one(home, monkeypatch):
    """Ждун одной карточки будит оркестратора её именем, не дожидаясь самой медленной."""
    from dsh_ import dsh_board, dsh_session
    dsh_wait.dsh_wait_expect('continuous-slow', owner='orch-6')
    dsh_wait.dsh_wait_expect('continuous-fast', owner='orch-6')
    monkeypatch.setattr(dsh_wait, 'dsh_wait_answered', _answered_only('fast'))
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last', lambda session, **kw: 'готово')
    monkeypatch.setattr(dsh_board, 'dsh_board_box_clear', lambda session, **kw: None)

    taken = dsh_wait.dsh_wait_run('orch-6', str(home / 'out'), timeout=5,
                                  sessions=['continuous-fast'], first=True, slot='continuous-fast')

    assert [row['session'] for row in taken] == ['continuous-fast']
    assert (home / 'out' / 'continuous-fast.md').read_text() == 'готово'
    # Медленная карточка осталась помеченной: её ждёт свой процесс, а не этот.
    assert dsh_wait.dsh_wait_pending('orch-6') == ['continuous-slow']


def test_per_card_waiters_do_not_extinguish_each_other(home):
    """Ждуны разных карточек одной сессии не гасят друг друга: ряд — часть имени файла."""
    first = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'dsh-board', 'wait'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-7', 'continuous-a'))).write_text(str(first.pid))

        dsh_wait._waiter_replace('orch-7', 'continuous-b')
        time.sleep(0.3)
        assert first.poll() is None

        dsh_wait._waiter_replace('orch-7', 'continuous-a')
        assert first.wait(timeout=5) != 0
    finally:
        first.kill()


def test_waiter_alive_counts_a_per_card_waiter(home):
    """Живость — по любому живому ждуну сессии; покрывает ли он метки — смотри `dsh_wait_waiter_gaps`."""
    waiter = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'dsh-board', 'wait'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-8', 'continuous-a'))).write_text(str(waiter.pid))
        assert dsh_wait.dsh_wait_waiter_alive('orch-8')
    finally:
        waiter.kill()
        waiter.wait(timeout=5)                        # zombie: os.kill(pid, 0) на него отвечает «жив»
    assert not dsh_wait.dsh_wait_waiter_alive('orch-8')


# ─── покрытие меток: пробелы ожидания (для застав и хуков) ───

def test_per_card_waiter_covers_only_its_own_card(home):
    """Ждун карточки A не покрывает карточку B: B остаётся в пробеле, хотя ждун жив."""
    dsh_wait.dsh_wait_expect('continuous-a', owner='orch-9')
    dsh_wait.dsh_wait_expect('continuous-b', owner='orch-9')
    waiter = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'dsh-board', 'wait'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-9', 'continuous-a'))).write_text(str(waiter.pid))
        assert dsh_wait.dsh_wait_waiter_gaps('orch-9') == ['continuous-b']
        assert dsh_wait.dsh_wait_waiter_alive('orch-9')      # живость — это одно, покрытие — другое
    finally:
        waiter.kill()
        waiter.wait(timeout=5)
    assert dsh_wait.dsh_wait_waiter_gaps('orch-9') == ['continuous-a', 'continuous-b']


def test_general_waiter_covers_every_mark(home):
    """Общий ждун (без ряда) покрывает все метки сессии; мёртвый — ничего."""
    dsh_wait.dsh_wait_expect('continuous-a', owner='orch-10')
    waiter = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'dsh-board', 'wait'])
    try:
        (home / os.path.basename(dsh_wait._waiter_path('orch-10'))).write_text(str(waiter.pid))
        assert dsh_wait.dsh_wait_waiter_gaps('orch-10') == []
    finally:
        waiter.kill()
        waiter.wait(timeout=5)
    assert dsh_wait.dsh_wait_waiter_gaps('orch-10') == ['continuous-a']


def test_wait_exits_when_marks_are_taken_during_the_wait(home, monkeypatch):
    """Метку сняли чужим забором, пока безымянный ждун спал: выйти сейчас, а не висеть 6 ч."""
    dsh_wait.dsh_wait_expect('continuous-ddd', owner='orch-11')
    calls = []

    def answered(sessions, **_kw):
        if not calls:                                  # первый виток: ответ забрал `dsh-board answer`
            calls.append(1)
            dsh_board.dsh_board_inbox_take('continuous-ddd', 1)
        return []

    monkeypatch.setattr(dsh_wait, 'dsh_wait_answered', answered)
    started = time.time()
    taken = dsh_wait.dsh_wait_run('orch-11', str(home / 'out'), timeout=60)
    assert taken == [] and time.time() - started < 5


# ─── мёртвые карточки и ответы не по метке (грабли 27–28.11) ───

def _board(monkeypatch, state=None, items=None, history=None):
    """Доска, список карточек и журналы — подставные (поверх `_silent_host`), сети нет."""
    all_items = lambda **kw: (items() if callable(items) else items) or []
    all_history = history or (lambda session, span=2, **kw: [])
    monkeypatch.setattr(dsh_board, 'dsh_board_state', lambda session='', **kw: state or {})
    monkeypatch.setattr(dsh_session, 'dsh_session_list', all_items)
    monkeypatch.setattr(dsh_board, 'dsh_session_list', all_items)   # `_inbox_scan` зовёт своё имя
    monkeypatch.setattr(dsh_session, 'dsh_session_history', all_history)
    monkeypatch.setattr(dsh_board, 'dsh_session_history', all_history)


def _item(key, running=False, turns=0, cwd='/srv/project', queue=0):
    """Карточка `session/list`; `queue` — сколько контента стоит в очереди следующего захода."""
    return {'sessionId': key, 'cwd': cwd, 'running': running, 'updatedAt': time.time() * 1000,
            'projections': {'values': {'title': key, 'sessionStats': {'turns': turns},
                                       'inbox': {'next-turn': [],
                                                 'next-step': [{'content': []}] * queue}}}}


def _end(at):
    """Хвост журнала: круг кончился в момент `at` обычным концом (не обрывом)."""
    return [{'type': 'turn/end', 'seq': 9, 'time': at * 1000, 'data': {'reason': {'kind': 'done'}}}]


def _took_fast(monkeypatch, text='готово'):
    """Забор ответа и уборка бокса — подставные; ждун забирает `text` в файл."""
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last', lambda session, after=0, **kw: text)
    monkeypatch.setattr(dsh_board, 'dsh_board_box_clear', lambda session, **kw: [])


def test_worktree_card_answer_wakes_the_waiter(home, monkeypatch):
    """Карточка копии (её cwd — технический workspace, не репозиторий) будит ждун как все."""
    card = 'continuous-wt00000001'
    dsh_wait.dsh_wait_expect(card, owner='orch-9')
    t0 = time.time()
    done = lambda: time.time() - t0 > 0.3
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    _board(monkeypatch, state={'robots': [card], 'archived': [], 'goals': []},
           items=lambda: [_item(card, running=not done(), turns=int(done()),
                                cwd=str(home / 'dsh-worktrees'))],
           history=lambda session, span=2, **kw: _end(t0 + 0.3) if done() else [])
    _took_fast(monkeypatch)

    taken = dsh_wait.dsh_wait_run('orch-9', str(home / 'out'), timeout=10)

    assert [row['session'] for row in taken] == [card]
    assert (home / 'out' / f'{card}.md').read_text() == 'готово'
    assert dsh_wait.dsh_wait_pending('orch-9') == []


def test_stale_answer_of_previous_round_is_not_the_new_one(home, monkeypatch):
    """`ask` репликой: у карточки лежал непрочитанным ответ прошлого круга — ждун ждёт новый."""
    card = 'continuous-ask0000002'
    dsh_wait.dsh_wait_expect(card, owner='orch-2')      # метка — позже старого ответа
    t0 = time.time()
    done = lambda: time.time() - t0 > 0.3
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    _board(monkeypatch, state={'robots': [card], 'archived': [],
                              'goals': [{'session': card, 'status': 'active'}]},  # новый круг в очереди
           items=lambda: [_item(card, turns=2 if done() else 1)],
           history=lambda session, span=2, **kw: _end(t0 + 0.3 if done() else t0 - 3600))
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last',
                        lambda session, after=0, **kw: 'второй круг' if done() else 'первый круг')
    monkeypatch.setattr(dsh_board, 'dsh_board_box_clear', lambda session, **kw: [])

    taken = dsh_wait.dsh_wait_run('orch-2', str(home / 'out'), timeout=10)

    assert [row['session'] for row in taken] == [card]
    assert (home / 'out' / f'{card}.md').read_text() == 'второй круг'   # не старый хвост карточки
    assert time.time() - t0 > 0.25                                      # дождались круга, а не хлама
    assert dsh_wait.dsh_wait_pending('orch-2') == []


def test_dead_cards_are_pruned_and_the_waiter_exits(home, monkeypatch):
    """Архивная и уснувшая без цели карточки не вешают ждун: метки сняты, отряд вышел."""
    live, archived, asleep = ('continuous-live00001', 'continuous-dead0001', 'continuous-sleep001')
    for card in (live, archived, asleep):
        dsh_wait.dsh_wait_expect(card, owner='orch-7')
    path = home / dsh_wait.DSH_WAIT_FILE
    rows = json.loads(path.read_text())
    for card in (archived, asleep):
        rows[card]['at'] = time.time() - dsh_wait.DSH_WAIT_DEAD_GRACE - 10
    path.write_text(json.dumps(rows))
    t0 = time.time()
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    _board(monkeypatch, state={'robots': [live, archived, asleep], 'archived': [archived], 'goals': []},
           items=[_item(live, turns=1), _item(archived), _item(asleep)],
           history=lambda session, span=2, **kw: _end(t0) if session == live else [])
    _took_fast(monkeypatch)

    taken = dsh_wait.dsh_wait_run('orch-7', str(home / 'out'), timeout=30)

    assert [row['session'] for row in taken] == [live]
    assert dsh_wait.dsh_wait_pending('orch-7') == []     # мёртвые метки сняты, а не висят до 12 ч
    assert time.time() - t0 < 15                        # без правки — висел бы весь `timeout`


def test_queued_goal_keeps_a_sleeping_card_alive(home, monkeypatch):
    """Спит без круга, но цель на доске ждёт мотора — ответ будет, метку не хороним."""
    card = 'continuous-queue0001'
    _board(monkeypatch, state={'goals': [{'session': card, 'status': 'active'}]}, items=[_item(card)])
    assert dsh_wait.dsh_wait_unreachable([card], {card: time.time() - 7000}) == []


def test_silent_card_without_goal_is_dead(home, monkeypatch):
    """Спит, цели нет, после метки ни одного круга — ответа не будет: метка мертва."""
    card = 'continuous-slept0002'
    _board(monkeypatch, items=[_item(card, turns=1)],
           history=lambda session, span=2, **kw: _end(time.time() - 10000))
    assert dsh_wait.dsh_wait_unreachable([card], {card: time.time() - 7000}) == [card]


def test_cancel_and_archive_drop_the_wait_mark(home, monkeypatch):
    """`cancel`/`archive` сняли круг руками — метка снимается сразу, застава хода не держит."""
    from dsh_ import dsh_board_cli
    card = 'continuous-gone0001'
    for command in ('cancel', 'archive'):
        dsh_wait.dsh_wait_expect(card, owner='orch-1')
        # Сам хост подставной (сети нет); снятие метки — контракт самих `dsh_board_*`
        # (у cancel это делает и CLI, у archive — он внутри; проверено в `dsh_board_test`).
        monkeypatch.setattr(dsh_board_cli, f'dsh_board_{command}',
                            lambda session, **kw: (dsh_wait.dsh_wait_done(session),
                                                   {'stopped': False, 'removed': []})[1])
        assert dsh_board_cli.dsh_board_cli_main([command, card]) == 0
        assert dsh_wait.dsh_wait_pending('orch-1') == []


def test_queued_round_outlives_the_dead_grace(home, monkeypatch):
    """Все моторы заняты чужим: круг в очереди заходов — карточка жива, метку не хороним."""
    waiting, sleeping = 'continuous-queue0002', 'continuous-slept0003'
    _board(monkeypatch, state={'goals': []},
           items=[_item(waiting, queue=1), _item(sleeping)])
    at = time.time() - 7000                      # обе метки старше `DSH_WAIT_DEAD_GRACE`
    assert dsh_wait.dsh_wait_unreachable([waiting], {waiting: at}) == []
    assert dsh_wait.dsh_wait_unreachable([sleeping], {sleeping: at}) == [sleeping]


def test_queued_round_is_awaited_until_done(home, monkeypatch):
    """Карточка вне реестра `robots`: очередь → бег → ответ — ждун выходит на ответе.

    Два грабеля 28.11 в одном сюжете: пока круг ждал мотора, `running` ложь и журнал пуст
    — ждун не должен был ни посчитать его готовым, ни похоронить метку; а когда круг
    кончился, ответа во «входящих» нет (карточка не в `robots`) — ждун обязан найти его
    в журнале и выйти, а не висеть до `DSH_WAIT_MAX_AGE` (`d98f4f43`).
    """
    card = 'continuous-queue0003'
    dsh_wait.dsh_wait_expect(card, owner='orch-3')
    t0 = time.time()
    started, done = lambda: time.time() - t0 > 0.25, lambda: time.time() - t0 > 0.5
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_DEAD_GRACE', 0.0)   # проверка мёртвости — каждый виток
    _board(monkeypatch, state={'robots': [], 'archived': [], 'goals': []},   # «входящие» — пусты навсегда
           items=lambda: [_item(card, running=started() and not done(),
                                turns=int(done()), queue=int(not started()))],
           history=lambda session, span=2, **kw: _end(t0 + 0.5) if done() else [])
    _took_fast(monkeypatch)

    taken = dsh_wait.dsh_wait_run('orch-3', str(home / 'out'), timeout=10)

    assert [row['session'] for row in taken] == [card]
    assert (home / 'out' / f'{card}.md').read_text() == 'готово'
    assert dsh_wait.dsh_wait_pending('orch-3') == []
    assert time.time() - t0 > 0.5               # не будил ответом «из очереди» и не выходил раньше


def test_answer_of_unregistered_card_is_found_in_journal(home, monkeypatch):
    """Жданная карточка не в `robots`, а круг кончился после метки — ответ ищется в журнале."""
    card = 'continuous-journal001'
    t0 = time.time()
    _board(monkeypatch, state={'robots': [], 'archived': [], 'goals': []},
           items=[_item(card, turns=1)], history=lambda session, span=2, **kw: _end(t0))
    rows = dsh_wait.dsh_wait_answered([card], marked_at={card: t0 - 100})
    assert [row['session'] for row in rows] == [card] and rows[0]['turns'] == 1
    assert dsh_wait.dsh_wait_answered([card], marked_at={card: t0 + 100}) == []  # круг был до метки
    cut = [{'type': 'turn/end', 'seq': 9, 'time': t0 * 1000, 'data': {'reason': {'kind': 'interrupted'}}}]
    _board(monkeypatch, state={'robots': []}, items=[_item(card, turns=1)],
           history=lambda session, span=2, **kw: cut)
    assert dsh_wait.dsh_wait_answered([card], marked_at={card: t0 - 100}) == []  # обрыв продолжит `revive`
    _board(monkeypatch, state={'robots': []}, items=[_item(card, turns=1)],
           history=lambda session, span=2, **kw: _end(t0))
    dsh_board.dsh_board_inbox_take(card, 1)                        # ответ уже забран другим
    assert dsh_wait.dsh_wait_answered([card], marked_at={card: t0 - 100}) == []


def test_named_waiter_exits_when_card_was_cancelled(home, monkeypatch):
    """Отменённая карточка не вешает названного ждуна: снятая метка — сигнал, а не потеря.

    Ждун `wait <карточка>` держит список фиксированным; без учёта снятия метки отменённая
    (или забранная чужим забором) карточка висиела бы до `timeout` — ход оркестратора
    заперт карточкой, ответа от которой уже никто не ждёт.
    """
    card = 'continuous-cancel00001'
    dsh_wait.dsh_wait_expect(card, owner='orch-cancel')
    fired = []

    def answered(sessions, **_kw):
        if not fired:                        # имитируем параллельный `dsh-board cancel <card>`:
            fired.append(1)                  # круг прерван, очередь снята, метка убрана
            dsh_wait.dsh_wait_done(card)
        return []

    monkeypatch.setattr(dsh_wait, 'dsh_wait_answered', answered)
    monkeypatch.setattr(dsh_wait, 'dsh_wait_unreachable', lambda *a, **kw: [])
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)

    started = time.time()
    taken = dsh_wait.dsh_wait_run('orch-cancel', str(home / 'out'), timeout=60, sessions=[card])

    assert taken == [] and fired and time.time() - started < 5   # не дождался бы и до timeout


def test_waiter_survives_flaky_host(home, monkeypatch):
    """Хост рвёт ответ посреди опроса — ждун пропускает виток и ждёт дальше, а не умирает.

    28.11: `IncompleteRead(0 bytes read)` по живому хосту (транспорт сворачивает его в
    `DshApiUnreachable`) вешал `wait` трейсбеком с кодом 1 — карточка оставалась неотвеченной.
    """
    card = 'continuous-flak00001'
    dsh_wait.dsh_wait_expect(card, owner='orch-flaky')
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    monkeypatch.setattr(dsh_board, 'dsh_board_inbox',
                        lambda **kw: [{'session': card, 'title': card, 'turns': 1, 'brief': ''}])
    monkeypatch.setattr(dsh_wait, 'dsh_wait_unreachable', lambda *a, **kw: [])
    left = {'fails': 2}

    def history(session, span=2, **kw):
        if left['fails']:                          # два витка хост рвёт ответ, третий — отвечает
            left['fails'] -= 1
            raise DshApiUnreachable('хост не ответил: IncompleteRead(0 bytes read)')
        return _end(time.time())
    monkeypatch.setattr(dsh_session, 'dsh_session_history', history)
    _took_fast(monkeypatch)

    started = time.time()
    taken = dsh_wait.dsh_wait_run('orch-flaky', str(home / 'out'), timeout=60)

    assert [row['session'] for row in taken] == [card] and time.time() - started < 10


def test_waiter_retries_a_failed_take(home, monkeypatch):
    """Ответ не удалось забрать из-за сбоя — не потеря: забор повторится на следующем витке."""
    card = 'continuous-flak00002'
    dsh_wait.dsh_wait_expect(card, owner='orch-flaky2')
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    monkeypatch.setattr(dsh_board, 'dsh_board_inbox',
                        lambda **kw: [{'session': card, 'title': card, 'turns': 1, 'brief': ''}])
    monkeypatch.setattr(dsh_wait, 'dsh_wait_unreachable', lambda *a, **kw: [])
    monkeypatch.setattr(dsh_session, 'dsh_session_history',
                        lambda session, span=2, **kw: _end(time.time()))
    _took_fast(monkeypatch)
    calls = {'n': 0}

    def answer_last(session, after=0, **kw):
        calls['n'] += 1
        if calls['n'] == 1:                        # забор ответа споткнулся о сетевой сбой —
            raise DshApiUnreachable('хост не ответил: таймаут')   # повторится на следующем витке
        return 'готово'
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last', answer_last)

    taken = dsh_wait.dsh_wait_run('orch-flaky2', str(home / 'out'), timeout=60)

    assert [row['session'] for row in taken] == [card]


# ── мёртвый круг: обрыв, который revive не поднял ──

def _cut_card(monkeypatch, card, cut_at, *, running=False, queue=False, goals=None,
              busy=None, revived=None):
    """Карточка-тишина: круг оборвался в момент `cut_at`, и поднять его некому.

    Те же замеры, что видит человек: `running` и очередь следующего захода пустые,
    на моторах доски (`dsh_board_working`) карточки нет, целей (`goals`) она не имеет,
    в хвосте журнала — `turn/end interrupted` (revive ещё этот обрыв не брал).
    """
    # `turns` > 0, как у живой карточки: иначе `dsh_wait_unreachable` хоронит метку раньше,
    # чем до неё доходит проверка мёртвого круга, — а в 02.12 круги у карточки были.
    item = {'sessionId': card, 'running': running, 'updatedAt': cut_at * 1000,
            'projections': {'values': {'sessionStats': {'turns': 3}}}}
    if queue:
        item['projections']['values']['inbox'] = {'next-turn': 'задача'}
    monkeypatch.setattr(dsh_session, 'dsh_session_list', lambda **kw: [item])
    events = [{'type': 'turn/end', 'seq': 42, 'time': cut_at * 1000,
               'data': {'reason': {'kind': 'interrupted'}}}]
    monkeypatch.setattr(dsh_session, 'dsh_session_history', lambda s, span=2, **kw: events)
    monkeypatch.setattr(dsh_board, 'dsh_board_state',
                        lambda session='', **kw: {'goals': goals or [], 'archived': []})
    monkeypatch.setattr(dsh_board, 'dsh_board_working', lambda **kw: busy or [])
    monkeypatch.setattr(dsh_board, 'dsh_board_revived', lambda: revived or {})


def test_dead_round_reported_when_revive_missed_it(home, monkeypatch):
    """Обрыв час назад, карточка ни на чём — круг мёртв, так и надо сказать ждуну."""
    card = 'continuous-dead00001'
    _cut_card(monkeypatch, card, time.time() - 3600)

    rows = dsh_wait.dsh_wait_dead_rounds([card])

    assert [row['session'] for row in rows] == [card]


def test_dead_round_gets_grace_to_be_revived(home, monkeypatch):
    """Свежий обрыв — не мёртвый: `revive --auto` ещё не опоздал (окно `DSH_WAIT_DEAD_REVIVE`)."""
    card = 'continuous-dead00002'
    _cut_card(monkeypatch, card, time.time() - dsh_wait.DSH_WAIT_DEAD_REVIVE + 30)

    assert dsh_wait.dsh_wait_dead_rounds([card]) == []


def test_fresh_task_on_cut_card_gets_grace_too(home, monkeypatch):
    """Свежеположенной задаче на карточке с давним обрывом — те же 180 с от метки:
    кэш списка мог ещё не показать начавшийся круг, а обрыв в хвосте — старый."""
    card = 'continuous-dead00003'
    _cut_card(monkeypatch, card, time.time() - 86400)

    assert dsh_wait.dsh_wait_dead_rounds([card], {card: time.time()}) == []
    assert [r['session'] for r in dsh_wait.dsh_wait_dead_rounds(
        [card], {card: time.time() - 86400})] == [card]


def test_dead_round_alive_by_any_known_signal(home, monkeypatch):
    """Любой живой признак не зовёт карточку в мёртвые: круг, очередь, мотор, цель,
    и обрыв, который revive уже брал."""
    card = 'continuous-dead00004'
    cut = time.time() - 3600
    _cut_card(monkeypatch, card, cut, running=True)
    assert dsh_wait.dsh_wait_dead_rounds([card]) == []
    _cut_card(monkeypatch, card, cut, queue=True)
    assert dsh_wait.dsh_wait_dead_rounds([card]) == []
    _cut_card(monkeypatch, card, cut, busy=[{'session': card}])
    assert dsh_wait.dsh_wait_dead_rounds([card]) == []
    _cut_card(monkeypatch, card, cut, goals=[{'session': card, 'status': 'active'}])
    assert dsh_wait.dsh_wait_dead_rounds([card]) == []
    _cut_card(monkeypatch, card, cut, revived={card: 42})      # промпт продолжения уже уходил
    assert dsh_wait.dsh_wait_dead_rounds([card]) == []


def test_wait_run_reports_dead_round_and_exits(home, monkeypatch):
    """02.12: метка висела 7 ч на мёртвом круге с плашкой «ещё работает». Ждун обязан
    отдать карточку строкой `dead`, снять метку и выйти, а не дотягивать до `--timeout`."""
    card = 'continuous-dead00005'
    (home / dsh_wait.DSH_WAIT_FILE).write_text(json.dumps(
        {card: {'owner': 'orch-dead', 'at': time.time() - 7200}}))
    _cut_card(monkeypatch, card, time.time() - 3600)
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)

    started = time.time()
    taken = dsh_wait.dsh_wait_run('orch-dead', str(home / 'out'), timeout=60)

    assert [row['session'] for row in taken] == [card]
    assert taken[0]['dead'] is True
    assert time.time() - started < 10
    assert dsh_wait.dsh_wait_pending('orch-dead') == []      # метка снята: будильник не звонит


# ── ответ без SUMMARY: ход, оборванный на полумысли (грабель 02.12) ──

def _half_answer_row(home, monkeypatch, card, owner, answer, fmt):
    """Карточка с меткой (`fmt` — формат требовали) ответила `answer` обычным концом; ждун забрал.

    Возвращает строку ждуна — по ней CLI решает, что печатать и каким кодом выходить.
    """
    dsh_wait.dsh_wait_expect(card, owner=owner, fmt=fmt)
    t0 = time.time()
    done = lambda: time.time() - t0 > 0.3
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    _board(monkeypatch, state={'robots': [card], 'archived': [], 'goals': []},
           items=lambda: [_item(card, running=not done(), turns=int(done()))],
           history=lambda session, span=2, **kw: _end(t0 + 0.3) if done() else [])
    _took_fast(monkeypatch, text=answer)
    return dsh_wait.dsh_wait_run(owner, str(home / 'out'), timeout=10)[0]


def test_half_thought_answer_is_flagged_incomplete(home, monkeypatch):
    """02.12: круг кончился нормально, но реплика — половина мысли при требовании формата.

    Правильный исход — не «🤖 ответ», а строка с `incomplete`: по ней CLI даёт подсказку
    допросить карточку и код 5.
    """
    row = _half_answer_row(home, monkeypatch, 'continuous-half00001', 'orch-half',
                           'Let me re-read `dsh_session_turn_reply` precisely:', fmt=True)

    assert row['session'] == 'continuous-half00001'
    assert row.get('incomplete') is True
    assert row['reason'] == 'нет SUMMARY'                    # причину называет то же правило, что и `revive`
    # ответ при этом забран как обычно: файл на месте, метка снята — ждун не виснет.
    assert (home / 'out' / 'continuous-half00001.md').exists()
    assert dsh_wait.dsh_wait_pending('orch-half') == []


def test_answer_ending_on_colon_is_flagged_precisely(home, monkeypatch):
    """03.12: строка итога есть, но реплика встала на двоеточии — ждун называет причину точнее.

    Именно так выглядит круг, который срезала сетевая ошибка: `turn/end` «completed»,
    а в ответе «…then commit:» — без `reason` ждун показал бы «ответ без SUMMARY» мимо дела.
    """
    row = _half_answer_row(home, monkeypatch, 'continuous-half00004', 'orch-half',
                           'SUMMARY: обзор готов\n\nFinal diff review, then commit:', fmt=True)

    assert row.get('incomplete') is True and row['reason'] == 'обрван на ":"'


def test_answer_with_summary_is_not_flagged(home, monkeypatch):
    """Итог на месте — ответа достаточно: формата требовали, и он соблюдён, ничего не помечено."""
    row = _half_answer_row(home, monkeypatch, 'continuous-half00002', 'orch-half',
                           'SUMMARY: тесты зелёные\n\nпрогнал полный набор, все прошли', fmt=True)

    assert not row.get('incomplete')


def test_half_thought_without_format_demand_is_not_flagged(home, monkeypatch):
    """Задача итога не просила (прямой промпт) — реплика без SUMMARY нормальна: не дефект."""
    row = _half_answer_row(home, monkeypatch, 'continuous-half00003', 'orch-half',
                           'Let me re-read `dsh_session_turn_reply` precisely:', fmt=False)

    assert not row.get('incomplete')


# ── цели на доске без метки: ждун и застава смотрят и на цели (грабель 03.12) ──

def _goal_card(home, monkeypatch, card, owner, *, text='сверить отчёт', answer='готово',
               status='active', answered_after=0.3):
    """Карточка с целью `owner` на доске и без метки; через `answered_after` с — круг кончен.

    Так goal'ы выглядят для ждуна, если их кладу не `add`-ом из сессии (из окна доски,
    или `add`-ом до метки): в `dsh-board.expected.json` пусто, работает реестр заводил.
    """
    dsh_saving.dsh_saving_owner_mark(card, owner=owner)
    goal = {'id': 'goal-' + card[-6:], 'session': card, 'status': status, 'text': text}
    t0 = time.time()
    done = lambda: time.time() - t0 > answered_after
    monkeypatch.setattr(dsh_wait, 'DSH_WAIT_POLL', 0.05)
    _board(monkeypatch, state={'robots': [card], 'archived': [], 'goals': [goal]},
           items=lambda: [_item(card, running=not done(), turns=int(done()))],
           history=lambda session, span=2, **kw: _end(t0 + answered_after) if done() else [])
    _took_fast(monkeypatch, text=answer)


def test_goal_without_mark_wakes_the_waiter(home, monkeypatch):
    """03.12: цель без метки — задача заводила карточки: ждун ждёт её и забирает ответ.

    Lead завёл три goal'а `--quota 1` и запустил `wait --out-dir` — тот сказал «ждать было
    нечего», карточки работали, ответы ушли в никуда. Требование формата из текста цели
    действует тем же правилом неполноценности, что и метка с `fmt`.
    """
    _goal_card(home, monkeypatch, 'continuous-goal0001', 'orch-goal',
               text='сверить выгрузку\n\n' + dsh_board.DSH_BOARD_BRIEF_ASK,
               answer='SUMMARY: сверка готова\n\nFinal diff review, then commit:')

    rows = dsh_wait.dsh_wait_run('orch-goal', str(home / 'out'), timeout=10)

    assert [row['session'] for row in rows] == ['continuous-goal0001']
    assert rows[0].get('incomplete') is True and rows[0]['reason'] == 'обрван на ":"'
    assert (home / 'out' / 'continuous-goal0001.md').exists()


def test_goal_of_another_session_is_not_waited(home, monkeypatch):
    """Цель на чужой карточке — не наша задача: ждун не находит её и выходит сразу."""
    _goal_card(home, monkeypatch, 'continuous-fore0001', 'chuzhij-lead', answered_after=0)

    started = time.time()
    assert dsh_wait.dsh_wait_run('orch-svoy', str(home / 'out'), timeout=30) == []
    assert time.time() - started < 5


def test_periodic_goal_delivers_answer_once(home, monkeypatch):
    """Периодическая цель (всегда `active`) отдаётся один раз: иначе ждун висел бы на ней до `timeout`."""
    _goal_card(home, monkeypatch, 'continuous-per00001', 'orch-per', answered_after=0)

    started = time.time()
    rows = dsh_wait.dsh_wait_run('orch-per', str(home / 'out'), timeout=30)

    assert len(rows) == 1 and time.time() - started < 5


def test_gap_lists_goal_card_with_unread_answer(home, monkeypatch):
    """Заставе цели тоже в счёт: goal без метки ответил, живого ждуна нет — ход держать."""
    _goal_card(home, monkeypatch, 'continuous-gap00001', 'orch-gap', answered_after=0)
    monkeypatch.setattr(dsh_board, 'dsh_board_working', lambda **kw: [])

    assert dsh_wait.dsh_wait_waiter_gaps('orch-gap') == ['continuous-gap00001']


def test_gap_skips_goal_that_is_between_rounds(home, monkeypatch):
    """Праздная периодическая цель (ни круга, непрочитанного ответа) не цепляет `Stop` вечно."""
    _goal_card(home, monkeypatch, 'continuous-idle0001', 'orch-idle', answered_after=3600)
    monkeypatch.setattr(dsh_board, 'dsh_board_working', lambda **kw: [])

    assert dsh_wait.dsh_wait_waiter_gaps('orch-idle') == []


# ── файл карточки держит ПОСЛЕДНИЙ круг, а не тот, что ждун собрал первым (грабель 03.12) ──

FULL_2 = 'SUMMARY: задача доделана\n\nвторой круг: тесты прогнаны, коммит собран'


def _second_round(home, monkeypatch, card, owner, *, answer=FULL_2, turns=2):
    """Круг 2 той же карточки: метка от `add … --quota 1`, ответ `answer`, у карточки `turns` кругов."""
    dsh_wait.dsh_wait_expect(card, owner=owner, fmt=True)
    t0 = time.time()
    _board(monkeypatch, state={'robots': [card], 'archived': [], 'goals': []},
           items=[_item(card, turns=turns)],
           history=lambda session, span=2, **kw: _end(t0))
    _took_fast(monkeypatch, text=answer)


def test_second_round_answer_replaces_the_collected_file(home, monkeypatch):
    """03.12: файл карточки — про последний круг, и реестр знает, какой именно это круг.

    Lead положил `add … --quota 1` («continue the task to completion»), карточка ответила
    полным SUMMARY, а застава `SessionStart` после сжатия всё ещё звала файл первого,
    срезанного круга: файла, который ждун обновляет, мало — хуку нужно знать, что в нём
    теперь круг 2 и он полноценный (`dsh_wait_answer_rows`).
    """
    card, owner = 'continuous-rnd2card1', 'orch-rnd2a'
    _half_answer_row(home, monkeypatch, card, owner,
                     'SUMMARY: обзор\n\nFinal diff review, then commit:', fmt=True)
    path = home / 'out' / f'{card}.md'
    assert path.read_text().endswith(':')                      # файл срезанного круга 1

    _second_round(home, monkeypatch, card, owner)
    rows = dsh_wait.dsh_wait_run(owner, str(home / 'out'), timeout=10)

    assert rows and rows[0]['out'] == str(path)
    assert path.read_text() == FULL_2                          # файл заменён, а не дополнен
    assert not rows[0].get('incomplete')
    assert dsh_wait.dsh_wait_answer_rows()[card]['turns'] == 2
    assert dsh_wait.dsh_wait_answer_rows()[card]['complete'] is True


def test_answer_taken_by_hand_refreshes_the_collected_file(home, monkeypatch):
    """Ответ забрал `dsh-board answer`, а не ждун, — файл карточки всё равно становится свежим.

    Так и было 03.12: ждун умер со своим кругом, полный ответ второго круга прочитали через
    `answer`, а хук `SessionStart` после сжатия перечислил старые файлы как «ready answers».
    """
    card, owner = 'continuous-rnd2card2', 'orch-rnd2b'
    _half_answer_row(home, monkeypatch, card, owner, 'SUMMARY: обзор\n\nthen commit:', fmt=True)
    _second_round(home, monkeypatch, card, owner)              # ответ лежит непрочитанным
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_answer_last', lambda session, **kw: FULL_2)
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, **kw: _item(card, turns=2))

    assert dsh_board_cli_main(['answer', card]) == 0

    assert (home / 'out' / f'{card}.md').read_text() == FULL_2
    assert dsh_wait.dsh_wait_pending(owner) == []


def test_empty_answer_is_not_written_as_a_ready_answer(home, monkeypatch):
    """Круг кончился пустой репликой — файла нет, строка помечена `empty`: 0 байт ≠ ответ."""
    card, owner = 'continuous-rnd2card3', 'orch-rnd2c'

    row = _half_answer_row(home, monkeypatch, card, owner, '', fmt=True)

    assert row.get('empty') is True and row.get('incomplete') is True
    assert not (home / 'out' / f'{card}.md').exists()
    assert dsh_wait.dsh_wait_answer_rows()[card]['empty'] is True


def test_wait_line_names_an_empty_answer_plainly(home):
    """Строка `wait` про пустой круг не врал «полный ответ: …» и не звал в несуществующий файл."""
    line = dsh_board_cli._wait_line({'session': 'continuous-rnd2card4', 'title': '',
                                     'brief': '', 'empty': True})

    assert 'continuous-rnd2card4' in line and 'полный ответ' not in line


# ── живой ждущий CLI — тоже ждун, а не пробел (дефект 03-04.12) ──

def _placing_board(monkeypatch):
    """Раскладка задач без хоста: модель, засечка и клад в бокс — условно успешные."""
    monkeypatch.setattr(dsh_board, 'dsh_board_model_of',
                        lambda session, **kw: {'provider': 'p', 'model': 'm'})
    monkeypatch.setattr(dsh_session, 'dsh_session_cursor', lambda session, **kw: 5)
    monkeypatch.setattr(dsh_board, 'dsh_session_cursor', lambda session, **kw: 5)
    monkeypatch.setattr(dsh_board, 'dsh_board_tool',
                        lambda session, name, args, **kw: {'goals': [
                            {'id': 'goal-1', 'status': 'active', 'session': session,
                             'text': args.get('text')}]})


def _no_answers_yet(monkeypatch):
    """`turn_reply`, который не отвечает: ждущий процесс висит в ожидании до разбудки тестом."""
    gate = threading.Event()

    def turn_reply(session, after, text, timeout=1800, **kw):
        if not gate.wait(15):
            raise AssertionError('тест не отпустил ожидание за 15 с')
        raise dsh_board.DshBoardPending('mock: круг ещё идёт')

    monkeypatch.setattr(dsh_board, 'dsh_session_turn_reply', turn_reply)
    return gate


def _waited_covers(cards, within=5.0) -> bool:
    """Ждём, пока реестр ждущих покажет все карточки (процесс дошёл до ожидания)."""
    deadline = time.time() + within
    while time.time() < deadline:
        if set(cards) <= dsh_board.dsh_board_waited():
            return True
        time.sleep(0.02)
    return False


def test_fanout_waiting_is_not_a_gap(home, monkeypatch):
    """03-04.12: фоновый `fanout`, ожидающий ответов, — ждун: застава отпускает ход.

    Lead раздал 5 задач `fanout tasks.json --out-dir out` и закончил ход — застава
    гнала его запускать второго ждуна на те же карточки, «никто не ждёт» при живом
    процессе. Их ответ заберёт он же, и на выходе разбудит сессию.
    """
    owner = 'orch-fan1'
    cards = ['continuous-fan00001', 'continuous-fan00002']
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', owner)
    _placing_board(monkeypatch)
    gate = _no_answers_yet(monkeypatch)
    rows = []

    thread = threading.Thread(
        target=lambda: rows.append(dsh_board.dsh_board_fanout(
            [{'text': f'задача {n}', 'session': card} for n, card in enumerate(cards)],
            timeout=60)), daemon=True)
    thread.start()
    try:
        assert _waited_covers(cards), 'живой ожидающий fanout не виден в реестре'
        assert dsh_wait.dsh_wait_waiter_gaps(owner) == []       # вердикт заставы во время ожидания
    finally:
        gate.set()
        thread.join(timeout=20)
    assert dsh_board.dsh_board_waited() == set()                # процесс ушёл — заметки с ним
    assert sorted(dsh_wait.dsh_wait_waiter_gaps(owner)) == cards   # снова некому ждать — снова пробел


def test_dead_waiting_process_gaps_again(home):
    """Заметки остались, а ждущий процесс мёртв: ответ не заберёт никто — застава держит ход."""
    card = 'continuous-fan00003'
    dsh_wait.dsh_wait_expect(card, owner='orch-fan3')
    dead = subprocess.Popen([sys.executable, '-c', 'pass'])
    dead.wait(timeout=10)
    (home / dsh_board.DSH_BOARD_WAITING).write_text(json.dumps({card: dead.pid}), encoding='utf-8')

    assert dsh_board.dsh_board_waited() == set()
    assert dsh_wait.dsh_wait_waiter_gaps('orch-fan3') == [card]


def test_new_wait_is_a_live_waiter(home, monkeypatch):
    """`dsh-board new … --ask "…" --wait`, ожидая ответ, — ждун тех же карточек (тот же реестр)."""
    owner, card = 'orch-new1', 'continuous-new00001'
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', owner)
    _placing_board(monkeypatch)
    gate = _no_answers_yet(monkeypatch)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_session_new', lambda *a, **kw: card)
    codes = []

    thread = threading.Thread(
        target=lambda: codes.append(dsh_board_cli_main(
            ['new', '/srv/project', 'задача', '--ask', 'сделай', '--wait', '--timeout', '60'])),
        daemon=True)
    thread.start()
    try:
        assert _waited_covers([card]), 'живой ожидающий `new --wait` не виден в реестре'
        assert dsh_wait.dsh_wait_waiter_gaps(owner) == []
    finally:
        gate.set()
        thread.join(timeout=20)
    assert codes == [0]                                         # «круг ещё идёт» — не ошибка
    assert dsh_wait.dsh_wait_waiter_gaps(owner) == [card]       # процесс вышел — пробел вернулся


def test_collect_is_a_live_waiter(home, monkeypatch):
    """`collect`, дособирающий оборванный `fanout`, — тоже живой ждун (03-04.12).

    Оркестратор перезапустился, `fanout` умер, `collect` идёт фоном — застава гнала
    «никто не ждёт», хотя ответы уже забирал этот процесс.
    """
    owner, card = 'orch-col1', 'continuous-col00001'
    dsh_wait.dsh_wait_expect(card, owner=owner)
    out_dir = str(home / 'fanout')
    dsh_fanout_log.dsh_fanout_log_start(out_dir, 0, {'session': card}, 'задача', 'сделай')
    monkeypatch.setattr(dsh_fanout_log, 'DSH_FANOUT_LOG_POLL', 0.05)
    polls = []

    def motors_busy(**kw):
        # каждый виток ожидания: карточка под живым процессом — заставе сказать нечего
        assert dsh_wait.dsh_wait_waiter_gaps(owner) == []
        polls.append(1)
        busy = [{'session': card}] if len(polls) < 2 else []
        return {'capacity': 4, 'queued': len(busy), 'working': busy, 'waiting': []}

    monkeypatch.setattr(dsh_board, 'dsh_board_motors_busy', motors_busy)
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last', lambda session, **kw: 'SUMMARY: готово')
    monkeypatch.setattr(dsh_session, 'dsh_session_find', lambda session, **kw: _item(card, turns=1))

    assert dsh_wait.dsh_wait_waiter_gaps(owner) == [card]       # до `collect` — настоящий пробел
    rows = dsh_fanout_log.dsh_fanout_log_collect(out_dir, timeout=10)

    assert [row['state'] for row in rows] == ['done'] and len(polls) == 2
    assert dsh_board.dsh_board_waited() == set()                # вышел — заметки сняты
