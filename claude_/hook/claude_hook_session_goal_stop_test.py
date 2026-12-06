"""Тесты заставы `Stop`: Goal сессии не отпускает ход, пока не достигнута.

Проверяется одно решение — какие обстоятельства ход отпускают, а какие держат.
Соседи (Goal, круг, план, ждуны, wakeup) подставлены: живого состояния нет,
`~/.dsh` и доска не трогаются.
"""
import time

from claude_.hook import claude_hook_session_goal_stop as gate

GOAL = {'goal': 'Разобрать тесты хуков', 'kind': 'goal', 'sid': 's-1'}


def _wire(monkeypatch, goal=None, state='go', plan='go', pending=(), gaps=(), wakeup=None, pid=4242):
    """Соседи подставные: цель, круг, план, ждуны и wakeup — какие захотим."""
    seen = {'keys': []}

    def get(*keys):
        seen['keys'].append(keys)
        return GOAL if goal is None else goal

    monkeypatch.setattr(gate, 'claude_hook_claude_pid', lambda: pid)
    monkeypatch.setattr(gate, 'claude_session_goal_get', get)
    monkeypatch.setattr(gate, 'claude_session_goal_round', lambda sid: {'state': state})
    monkeypatch.setattr(gate, 'claude_session_goal_plan_next', lambda sid: {'state': plan})
    monkeypatch.setattr(gate, 'dsh_wait_pending', lambda session: list(pending))
    monkeypatch.setattr(gate, 'dsh_wait_waiter_gaps', lambda session, marks=None: list(gaps))
    monkeypatch.setattr(gate, 'claude_session_tokens',
                        lambda rows: {'s-1': {'wakeup': wakeup}} if wakeup is not None else {})
    return seen


def _check(data=None):
    return gate.claude_hook_session_goal_stop_check(data or {'session_id': 's-1'})


def test_goalless_session_releases_the_turn(monkeypatch):
    _wire(monkeypatch, goal={})
    assert _check() == ''


def test_loop_is_not_held_only_goal_is(monkeypatch):
    _wire(monkeypatch, goal={'goal': 'круг', 'kind': 'loop'})
    assert _check() == ''
    _wire(monkeypatch, goal={'goal': 'круг'})                     # вид по умолчанию — loop
    assert _check() == ''


def test_round_not_go_releases(monkeypatch):
    for state in ('pause', 'stop', 'wait'):                      # предохранитель, снятие, вопрос человеку
        _wire(monkeypatch, state=state)
        assert _check() == ''


def test_plan_with_every_open_step_asking_releases(monkeypatch):
    _wire(monkeypatch, plan='wait')
    assert _check() == ''


def test_subagents_all_under_live_waiters_release(monkeypatch):
    _wire(monkeypatch, pending=['continuous-aaaa1111'], gaps=[])
    assert _check() == ''


def test_pending_mark_without_a_waiter_holds_the_turn(monkeypatch):
    """Ответ субагента уходит в никуда: ждун умер — ход не отпускать."""
    _wire(monkeypatch, pending=['continuous-aaaa1111'], gaps=['continuous-aaaa1111'])
    assert 'GOAL is not achieved' in _check()


def test_scheduled_wakeup_releases(monkeypatch):
    _wire(monkeypatch, wakeup={'at': time.time() + 300})         # модель взяла паузу сама
    assert _check() == ''


def test_wakeup_marked_stop_does_not_release(monkeypatch):
    _wire(monkeypatch, wakeup={'at': time.time() + 300, 'stop': 1})
    assert _check() != ''


def test_wakeup_that_already_passed_holds(monkeypatch):
    _wire(monkeypatch, wakeup={'at': time.time() - 1})
    assert _check() != ''


def test_held_turn_names_goal_and_both_commands(monkeypatch):
    _wire(monkeypatch)
    text = _check()
    assert GOAL['goal'] in text
    assert 'claude_session_goal done s-1' in text                # чем ход закрывается
    assert 'claude_session_goal_plan ask s-1' in text            # чем ход отпускается по плану
    assert 'run_in_background: true' in text                     # субагенты — фоном, не в ходу


def test_resumed_session_is_named_by_the_goal_sid(monkeypatch):
    """После `/resume` id разговора новый, а Goal знает прежний — указывать надо его."""
    _wire(monkeypatch, goal={'goal': 'G', 'kind': 'goal', 'sid': 'old-9'})
    text = _check({'session_id': 'new-1'})
    assert 'done old-9' in text
    assert 'done new-1' not in text


def test_goal_is_looked_up_by_session_and_by_pid(monkeypatch):
    seen = _wire(monkeypatch, goal={})
    _check({'session_id': 's-1'})
    assert seen['keys'][0] == ('s-1', 'pid:4242')                # ключ процесса — страховка от /resume


def test_without_a_claude_pid_the_second_key_is_empty(monkeypatch):
    seen = _wire(monkeypatch, pid=0, goal={})
    _check({'session_id': 's-1'})
    assert seen['keys'][0] == ('s-1', '')
