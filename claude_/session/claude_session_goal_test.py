"""`claude_session_goal`: цель сессии, круг (`round`), записи, тревога, `done`, `ask`, `seen`.

Файлы целей, записей и снимков окон — во временном каталоге; настоящий `~/.cache` не трогается.
Окно подписки подменяется снимком (`_claude_session_goal_limits` либо файлом в каталоге снимков).
"""
import json
import sys
import time
from pathlib import Path

_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

import claude_.session.claude_session_goal as goal

SID = 'sid-1'


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(goal, 'CLAUDE_SESSION_GOAL_FILE', str(tmp_path / 'goals.json'))
    monkeypatch.setattr(goal, 'CLAUDE_SESSION_GOAL_NOTES', str(tmp_path / 'notes'))
    monkeypatch.setattr(goal, 'DSH_SAVING_RATE_DIR', str(tmp_path / 'rate'))
    return tmp_path


def _limits(monkeypatch, five=None, seven=None):
    now = time.time()
    data = {}
    if five is not None:
        data['five_hour'] = {'used_percentage': five, 'resets_at': now + 3600}
    if seven is not None:
        data['seven_day'] = {'used_percentage': seven, 'resets_at': now + 86400}
    monkeypatch.setattr(goal, '_claude_session_goal_limits', lambda session_id: data)


def _notes(session_id=SID):
    path = Path(goal.claude_session_goal_notes_path(session_id))
    return path.read_text(encoding='utf-8') if path.exists() else ''


# ---------- постановка и снятие ----------

def test_set_and_get_by_both_keys():
    goal.claude_session_goal_set('чинить', SID, pid=42, kind='goal')
    assert goal.claude_session_goal_get(SID)['goal'] == 'чинить'
    assert goal.claude_session_goal_get('pid:42')['kind'] == 'goal'
    assert goal.claude_session_goal_get('other') == {}
    assert goal.claude_session_goal_get('', None) == {}


def test_default_kind_is_loop():
    goal.claude_session_goal_set('следить', SID)
    assert goal.claude_session_goal_get(SID)['kind'] == 'loop'


def test_empty_goal_removes_both_keys():
    goal.claude_session_goal_set('x', SID, pid=7)
    goal.claude_session_goal_set('', SID, pid=7)
    assert goal.claude_session_goal_get(SID, 'pid:7') == {}


def test_remove_leaves_other_sessions():
    goal.claude_session_goal_set('a', 'one')
    goal.claude_session_goal_set('b', 'two')
    goal.claude_session_goal_set('', 'one')
    assert goal.claude_session_goal_get('two')['goal'] == 'b'


def test_corrupt_file_reads_as_empty(sandbox):
    (sandbox / 'goals.json').write_text('{oops', encoding='utf-8')
    assert goal.claude_session_goal_get(SID) == {}
    goal.claude_session_goal_set('x', SID)
    assert goal.claude_session_goal_get(SID)['goal'] == 'x'


def test_real_cache_untouched(sandbox):
    goal.claude_session_goal_set('x', SID)
    assert (sandbox / 'goals.json').exists()


# ---------- round ----------

def test_round_stop_without_goal():
    verdict = goal.claude_session_goal_round(SID)
    assert verdict['state'] == 'stop'


def test_round_go(monkeypatch):
    _limits(monkeypatch, five=10, seven=10)
    goal.claude_session_goal_set('x', SID)
    verdict = goal.claude_session_goal_round(SID)
    assert verdict == {'state': 'go', 'goal': 'x', 'sleep': 0, 'reason': ''}


def test_round_go_without_snapshot():
    goal.claude_session_goal_set('x', SID)
    assert goal.claude_session_goal_round(SID)['state'] == 'go'


@pytest.mark.parametrize('five,seven,state', [
    (goal.CLAUDE_SESSION_GOAL_PAUSE_5H - 1, 0, 'go'),
    (goal.CLAUDE_SESSION_GOAL_PAUSE_5H, 0, 'pause'),
    (0, goal.CLAUDE_SESSION_GOAL_PAUSE_7D - 1, 'go'),
    (0, goal.CLAUDE_SESSION_GOAL_PAUSE_7D, 'pause'),
])
def test_round_threshold(monkeypatch, five, seven, state):
    _limits(monkeypatch, five=five, seven=seven)
    goal.claude_session_goal_set('x', SID)
    assert goal.claude_session_goal_round(SID)['state'] == state


def test_round_pause_sleep_and_mark(monkeypatch):
    _limits(monkeypatch, five=95)
    goal.claude_session_goal_set('x', SID)
    verdict = goal.claude_session_goal_round(SID)
    assert verdict['state'] == 'pause'
    assert 3600 < verdict['sleep'] <= 3700
    assert '5 ч' in verdict['reason'] and '95%' in verdict['reason']
    item = goal.claude_session_goal_get(SID)
    assert item['paused_until'] > time.time()
    assert item['paused_why'] == verdict['reason']
    # Goal с паузой не снимается.
    assert item['goal'] == 'x'


def test_round_week_checked_before_five_hours(monkeypatch):
    _limits(monkeypatch, five=99, seven=99)
    goal.claude_session_goal_set('x', SID)
    assert 'неделя' in goal.claude_session_goal_round(SID)['reason']


def test_round_go_clears_pause_mark(monkeypatch):
    _limits(monkeypatch, five=95)
    goal.claude_session_goal_set('x', SID)
    goal.claude_session_goal_round(SID)
    _limits(monkeypatch, five=5)
    assert goal.claude_session_goal_round(SID)['state'] == 'go'
    item = goal.claude_session_goal_get(SID)
    assert 'paused_until' not in item and 'paused_why' not in item


def test_round_expired_window_is_ignored(monkeypatch):
    monkeypatch.setattr(goal, '_claude_session_goal_limits', lambda s: {
        'five_hour': {'used_percentage': 99, 'resets_at': time.time() - 10}})
    goal.claude_session_goal_set('x', SID)
    assert goal.claude_session_goal_round(SID)['state'] == 'go'


def test_round_wait_when_asking():
    goal.claude_session_goal_set('x', SID, kind='goal')
    goal.claude_session_goal_ask(SID, 'какой вариант?')
    verdict = goal.claude_session_goal_round(SID)
    assert verdict['state'] == 'wait' and verdict['sleep'] == 3600


def test_round_stop_when_done():
    goal.claude_session_goal_set('x', SID, kind='goal')
    goal.claude_session_goal_done(SID, 'готово')
    assert goal.claude_session_goal_round(SID)['state'] == 'stop'


def test_round_reads_snapshot_file(sandbox):
    now = time.time()
    rate = sandbox / 'rate'
    rate.mkdir()
    (rate / 'a.json').write_text(json.dumps({
        'session_id': SID, 'at': now,
        'rate_limits': {'five_hour': {'used_percentage': 80, 'resets_at': now + 1000},
                        'seven_day': {'used_percentage': 10, 'resets_at': now + 400000}}}))
    (rate / 'broken.json').write_text('not json')
    goal.claude_session_goal_set('x', SID)
    assert goal.claude_session_goal_round(SID)['state'] == 'pause'


def test_snapshot_latest_of_same_account(sandbox):
    now = time.time()
    rate = sandbox / 'rate'
    rate.mkdir()
    week = now + 400000

    def snap(name, sid, at, used):
        (rate / name).write_text(json.dumps({
            'session_id': sid, 'at': at,
            'rate_limits': {'five_hour': {'used_percentage': used, 'resets_at': now + 1000},
                            'seven_day': {'used_percentage': 1, 'resets_at': week}}}))

    snap('old.json', SID, now - 500, 10)
    snap('new.json', 'neighbour', now, 90)
    # Чужой аккаунт (недельный сброс на дни дальше) в счёт не идёт.
    (rate / 'alien.json').write_text(json.dumps({
        'session_id': 'alien', 'at': now + 5,
        'rate_limits': {'five_hour': {'used_percentage': 1, 'resets_at': now + 1000},
                        'seven_day': {'used_percentage': 1, 'resets_at': week + 5 * 86400}}}))
    assert goal._claude_session_goal_limits(SID)['five_hour']['used_percentage'] == 90


def test_limits_empty_without_snapshots():
    assert goal._claude_session_goal_limits(SID) == {}


# ---------- note / alert ----------

def test_note_without_goal_is_false():
    assert goal.claude_session_goal_note(SID, 'итог') is False
    assert _notes() == ''


def test_note_records_last_and_file():
    goal.claude_session_goal_set('x', SID, pid=5)
    assert goal.claude_session_goal_note(SID, 'круг 1') is True
    for key in (SID, 'pid:5'):
        item = goal.claude_session_goal_get(key)
        assert item['last'] == 'круг 1' and item['last_at'] > 0
        assert 'alert' not in item
    assert 'круг 1' in _notes() and '⚠' not in _notes()
    goal.claude_session_goal_note(SID, 'круг 2')
    assert _notes().count('\n') == 2


def test_note_truncates_last_not_file():
    goal.claude_session_goal_set('x', SID)
    text = 'я' * (goal.CLAUDE_SESSION_GOAL_LAST + 50)
    goal.claude_session_goal_note(SID, text, alert=True)
    item = goal.claude_session_goal_get(SID)
    assert len(item['last']) == len(item['alert']) == goal.CLAUDE_SESSION_GOAL_LAST
    assert text in _notes()


def test_note_alert_marks():
    goal.claude_session_goal_set('x', SID)
    goal.claude_session_goal_note(SID, 'ошибка в логе', alert=True)
    item = goal.claude_session_goal_get(SID)
    assert item['alert'] == 'ошибка в логе' and item['alert_at'] > 0
    assert '⚠ ошибка в логе' in _notes()


def test_note_finds_goal_by_sid_field_after_resume():
    goal.claude_session_goal_set('x', 'old-sid', pid=9)
    # ключ `pid:9` хранит `sid: old-sid` — запись находится и по нему
    assert goal.claude_session_goal_note('old-sid', 'ok') is True


# ---------- done ----------

def test_done_without_goal():
    assert goal.claude_session_goal_done(SID, 'x') is False


def test_done_marks_and_notes():
    goal.claude_session_goal_set('x', SID, pid=3, kind='goal')
    assert goal.claude_session_goal_done(SID, 'тесты зелёные') is True
    for key in (SID, 'pid:3'):
        item = goal.claude_session_goal_get(key)
        assert item['done_at'] > 0
        assert item['last'] == 'Достигнута: тесты зелёные'
    assert 'Достигнута: тесты зелёные' in _notes()


# ---------- ask / seen ----------

def test_ask_without_goal():
    assert goal.claude_session_goal_ask(SID, 'q?') is False


def test_ask_marks_and_notes():
    goal.claude_session_goal_set('x', SID, kind='goal')
    assert goal.claude_session_goal_ask(SID, 'что делать?') is True
    item = goal.claude_session_goal_get(SID)
    assert item['asking'] == 'что делать?' and item['asking_at'] > 0
    assert '❓ что делать?' in _notes()


def test_seen_clears_alert_and_question():
    goal.claude_session_goal_set('x', SID, pid=8, kind='goal')
    goal.claude_session_goal_note(SID, 'событие', alert=True)
    goal.claude_session_goal_ask(SID, 'вопрос')
    goal.claude_session_goal_seen(SID)
    for key in (SID, 'pid:8'):
        item = goal.claude_session_goal_get(key)
        assert not {'alert', 'alert_at', 'asking', 'asking_at'} & item.keys()
        assert item['goal'] == 'x' and item['last']
    assert goal.claude_session_goal_round(SID)['state'] == 'go'


def test_seen_by_pid_only():
    goal.claude_session_goal_set('x', SID, pid=8)
    goal.claude_session_goal_note(SID, 'событие', alert=True)
    goal.claude_session_goal_seen('', 8)
    # Снимается запись ключа процесса; запись по sessionId — отдельная, её снимает seen(sessionId).
    assert 'alert' not in goal.claude_session_goal_get('pid:8')
    assert 'alert' in goal.claude_session_goal_get(SID)


def test_seen_does_not_touch_file_when_nothing_to_clear(sandbox):
    goal.claude_session_goal_set('x', SID)
    path = sandbox / 'goals.json'
    before = path.stat().st_mtime_ns
    goal.claude_session_goal_seen(SID)
    goal.claude_session_goal_seen('nobody', 0)
    assert path.stat().st_mtime_ns == before


def test_seen_other_session_untouched():
    goal.claude_session_goal_set('a', 'one')
    goal.claude_session_goal_set('b', 'two')
    goal.claude_session_goal_note('one', 'e1', alert=True)
    goal.claude_session_goal_note('two', 'e2', alert=True)
    goal.claude_session_goal_seen('one')
    assert 'alert' not in goal.claude_session_goal_get('one')
    assert goal.claude_session_goal_get('two')['alert'] == 'e2'


# ---------- текст круга ----------

def test_loop_text_kinds():
    text_goal = goal.claude_session_goal_loop('цель', SID, 'goal')
    text_loop = goal.claude_session_goal_loop('цель', SID)
    assert f'done {SID}' in text_goal and f'round {SID}' in text_goal
    assert 'done' not in text_loop.split('One round:')[0]
    assert 'never ends' in text_loop


# ---------- командная строка ----------

def _cli(monkeypatch, capsys, *args):
    import runpy
    monkeypatch.setattr(sys, 'argv', ['goal', *args])
    monkeypatch.delitem(sys.modules, 'claude_.session.claude_session_goal', raising=False)
    code = 0
    try:
        runpy.run_module('claude_.session.claude_session_goal', run_name='__main__')
    except SystemExit as exit_:
        code = exit_.code
    sys.modules['claude_.session.claude_session_goal'] = goal
    return code, capsys.readouterr().out.strip()


def test_cli_flow(monkeypatch, capsys, sandbox):
    # CLI запускается как свежий модуль — подставляем пути через уже изменённый файл констант.
    import claude_.session.claude_session_goal as fresh_src  # noqa: F401
    goal.claude_session_goal_set('цель', SID, kind='goal')

    real = (goal.CLAUDE_SESSION_GOAL_FILE, goal.CLAUDE_SESSION_GOAL_NOTES, goal.DSH_SAVING_RATE_DIR)
    import dsh_.dsh_saving as saving
    monkeypatch.setattr(saving, 'DSH_SAVING_RATE_DIR', real[2])
    # Свежий __main__ перечитает константы: направим их на tmp через HOME.
    monkeypatch.setenv('HOME', str(sandbox / 'home'))
    (sandbox / 'home' / '.cache').mkdir(parents=True)
    (sandbox / 'home' / '.cache' / 'claude-session-goals.json').write_text(
        (sandbox / 'goals.json').read_text(encoding='utf-8'), encoding='utf-8')

    assert _cli(monkeypatch, capsys, 'get', SID) == (0, 'цель')
    # GO и за ним свежие правила круга — их читает /loop на каждом круге.
    code, out = _cli(monkeypatch, capsys, 'round', SID)
    assert out.splitlines()[0] == 'GO' and 'Each step' in out
    assert _cli(monkeypatch, capsys, 'note', SID, '--alert', 'жар')[0] == 0
    assert _cli(monkeypatch, capsys, 'ask', SID, 'как', 'быть')[0] == 0
    assert _cli(monkeypatch, capsys, 'round', SID)[1] == 'WAIT'
    assert _cli(monkeypatch, capsys, 'done', SID, 'всё')[0] == 0
    assert _cli(monkeypatch, capsys, 'round', SID)[1] == 'STOP'
    assert _cli(monkeypatch, capsys, 'note', 'nobody', 'x')[0] == 1
    assert _cli(monkeypatch, capsys, 'bogus', SID)[0] == 2


def test_hold_stops_rounds_until_released(monkeypatch):
    _limits(monkeypatch)
    goal.claude_session_goal_set('earn', SID, 4242, 'goal')
    assert goal.claude_session_goal_hold(SID, 4242) is True
    assert goal.claude_session_goal_get('pid:4242')['held_at'] > 0
    verdict = goal.claude_session_goal_round(SID)
    assert verdict['state'] == 'stop' and 'g +' in verdict['reason']
    goal.claude_session_goal_hold(SID, 4242, held=False)
    assert 'held_at' not in goal.claude_session_goal_get(SID)
    assert goal.claude_session_goal_round(SID)['state'] == 'go'


def test_hold_without_goal_is_false():
    assert goal.claude_session_goal_hold('nobody') is False


def test_hook_hold_cancels_waited_cards(monkeypatch, capsys):
    import io
    import claude_.hook.claude_hook_session_goal as hook
    import dsh_.dsh_board as board
    import dsh_.dsh_wait as wait
    goal.claude_session_goal_set('earn', SID, 0, 'goal')
    cancelled, done = [], []
    monkeypatch.setattr(hook, 'claude_hook_claude_pid', lambda: 0)
    monkeypatch.setattr(wait, 'dsh_wait_pending', lambda owner: ['card-a', 'card-b'] if owner == SID else [])
    monkeypatch.setattr(wait, 'dsh_wait_done', done.append)
    monkeypatch.setattr(board, 'dsh_board_cancel', cancelled.append)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'prompt': 'g =', 'session_id': SID})))
    assert hook.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert cancelled == ['card-a', 'card-b'] and done == ['card-a', 'card-b']
    assert 'card-a, card-b' in out['hookSpecificOutput']['additionalContext']
    assert goal.claude_session_goal_get(SID)['held_at'] > 0
