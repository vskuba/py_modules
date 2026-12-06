"""Тесты хука цели сессии `l `/`g `: разбор префикса, постановка, снятие, пауза и подъём.

Дом — `tmp_path` через `HOME` (таблица целей и записи кругов идут в `~/.cache`), процесс
`claude` и карточки на моторах подменены: живого хоста, `dsh-board` и настоящего кэша не
трогаем. Проверяется решение хука — что легло в таблицу целей и что увидела модель в
`additionalContext`, — а не то, что моки были вызваны.
"""
import io
import json
import sys

import pytest

from claude_.hook import claude_hook_session_goal as hook
from claude_.session import claude_session_goal as store
from dsh_ import dsh_board, dsh_wait

SID = 'sid-1'
PID = 4242
CARD_A = 'continuous-aaaa1111-2222-3333-4444-555566667777'
CARD_B = 'continuous-bbbb1111-2222-3333-4444-555566667777'


@pytest.fixture(autouse=True)
def stage(tmp_path, monkeypatch):
    """⚠ Autouse: без подмены `HOME` тесты пишут в настоящий `~/.cache` таблицы целей."""
    monkeypatch.setenv('HOME', str(tmp_path))
    # Второй слой изоляции: файлы целей и записей кругов — прямо в tmp, а не только через `HOME`.
    monkeypatch.setattr(store, 'CLAUDE_SESSION_GOAL_FILE', str(tmp_path / 'goals.json'))
    monkeypatch.setattr(store, 'CLAUDE_SESSION_GOAL_NOTES', str(tmp_path / 'notes'))
    monkeypatch.delenv('DSH_PERMISSION_MODE', raising=False)
    monkeypatch.setattr(hook, 'claude_hook_claude_pid', lambda: PID)
    cards = {'pending': [CARD_A, CARD_B], 'cancelled': [], 'done': [], 'broken': set()}

    def cancel(card):
        if card in cards['broken']:
            raise RuntimeError('хост недоступен')
        cards['cancelled'].append(card)
        return {'state': 'cancelled'}

    monkeypatch.setattr(dsh_board, 'dsh_board_cancel', cancel)
    monkeypatch.setattr(dsh_wait, 'dsh_wait_pending', lambda owner: list(cards['pending']) if owner else [])
    monkeypatch.setattr(dsh_wait, 'dsh_wait_done', lambda card: cards['done'].append(card))
    cards['set'] = lambda *names: cards['broken'].update(names)
    return cards


def _run(monkeypatch, capsys, **data):
    """Один ход хука: код, stdout и stderr."""
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(data, ensure_ascii=False)))
    code = hook.main()
    caught = capsys.readouterr()
    return {'code': code, 'out': caught.out, 'err': caught.err,
            'payload': json.loads(caught.out) if caught.out.strip() else {}}


def _say(monkeypatch, capsys, prompt, session_id=SID):
    return _run(monkeypatch, capsys, prompt=prompt, session_id=session_id)


def _record(session_id=SID):
    return store.claude_session_goal_get(session_id)


# ————— разбор префикса —————

@pytest.mark.parametrize('prompt, expected', [
    ('g Довести тесты до зелёных', ('Довести тесты до зелёных', 'goal')),
    ('l Следить за логами', ('Следить за логами', 'loop')),
    ('  l   x  ', ('x', 'loop')),
    ('g цель\nи во второй строке', ('цель\nи во второй строке', 'goal')),
    ('g -', ('', 'goal')), ('g стоп', ('', 'goal')), ('g STOP', ('', 'goal')),
    ('l -', ('', 'loop')),
    ('g =', ('=', 'goal')), ('l =', ('=', 'loop')), ('g +', ('+', 'goal')),
])
def test_prefixes_parsed(prompt, expected):
    assert hook.claude_hook_session_goal_match(prompt) == expected, prompt


@pytest.mark.parametrize('prompt', [
    '', None, 'g', 'g   ', 'g- x', 'gg x', 'l' , 'привет',
    'G найти причину', 'L следить',                  # заглавная — обычное начало фразы
    'сначала l цель', 'x g цель',
])
def test_not_a_goal_prompt(prompt):
    assert hook.claude_hook_session_goal_match(prompt) is None, prompt


def test_document_is_too_long_to_be_a_goal():
    """2000 знаков — ещё цель, 2001 — документ: он должен пойти обычным сообщением."""
    assert hook.claude_hook_session_goal_match('g ' + 'x' * 2000) is not None
    assert hook.claude_hook_session_goal_match('g ' + 'x' * 2001) is None


# ————— постановка цели —————

def test_goal_message_saves_the_goal_under_both_keys(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'g Довести тесты до зелёных')
    assert got['code'] == 0
    assert _record()['goal'] == 'Довести тесты до зелёных' and _record()['kind'] == 'goal'
    assert store.claude_session_goal_get(f'pid:{PID}')['goal'] == 'Довести тесты до зелёных'


def test_goal_message_orders_the_model_to_start_the_loop(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'g Довести тесты до зелёных')
    context = got['payload']['hookSpecificOutput']['additionalContext']
    assert got['payload']['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit'
    assert 'GOAL' in context and 'Довести тесты до зелёных' in context
    assert f'round {SID}' in context              # круг начинается с проверки цели


def test_loop_letter_keeps_the_loop_kind(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'l Следить за логами')
    assert _record()['kind'] == 'loop'
    assert 'LOOP' in got['payload']['hookSpecificOutput']['additionalContext']


def test_oversized_document_is_not_stored(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'g ' + 'x' * 2001)
    assert (got['code'], got['out']) == (0, '') and _record() == {}


# ————— снятие цели —————

def test_minus_removes_the_goal_and_orders_the_loop_stopped(monkeypatch, capsys):
    _say(monkeypatch, capsys, 'g Чинить баг')
    got = _say(monkeypatch, capsys, 'g -')
    assert _record() == {} and store.claude_session_goal_get(f'pid:{PID}') == {}
    assert 'removed' in got['payload']['hookSpecificOutput']['additionalContext']


# ————— обычное сообщение и ответ в AskUserQuestion —————

def test_plain_message_carries_nothing_but_disarms_the_alarm(monkeypatch, capsys):
    _say(monkeypatch, capsys, 'l Следить за логами')
    store.claude_session_goal_note(SID, 'упало исключение', alert=True)
    got = _say(monkeypatch, capsys, 'а теперь попиши тесты')
    assert (got['code'], got['out']) == (0, '')
    assert _record()['goal'] == 'Следить за логами' and 'alert' not in _record()


def test_ask_answer_event_has_no_prompt_but_clears_the_question(monkeypatch, capsys):
    """`PostToolUse` на `AskUserQuestion`: `prompt` нет — хук обязан только погасить тревогу."""
    _say(monkeypatch, capsys, 'g Чинить баг')
    store.claude_session_goal_ask(SID, 'какую ветку брать?')
    got = _run(monkeypatch, capsys, session_id=SID)
    assert (got['code'], got['out']) == (0, '')
    assert 'asking' not in _record()


# ————— пауза `g =` —————

def test_pause_without_a_goal_blocks_and_changes_nothing(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'g =')
    assert got['payload']['decision'] == 'block' and 'паузу' in got['payload']['reason']
    assert _record() == {}


def test_pause_stops_rounds_and_cancels_waited_cards(stage, monkeypatch, capsys):
    _say(monkeypatch, capsys, 'g Держать релиз зелёным')
    got = _say(monkeypatch, capsys, 'g =')
    assert 'held_at' in _record()
    assert store.claude_session_goal_round(SID)['state'] == 'stop'   # круги действительно стоят
    assert sorted(stage['cancelled']) == sorted([CARD_A, CARD_B])
    assert sorted(stage['done']) == sorted([CARD_A, CARD_B])         # метки ждуна сняты
    context = got['payload']['hookSpecificOutput']['additionalContext']
    assert 'PAUSED' in context and CARD_A in context and CARD_B in context


def test_one_unreachable_card_does_not_hold_the_others(stage, monkeypatch, capsys):
    stage['set'](CARD_A)
    _say(monkeypatch, capsys, 'l Следить за логами')
    got = _say(monkeypatch, capsys, 'l =')
    assert stage['cancelled'] == [CARD_B] and sorted(stage['done']) == sorted([CARD_A, CARD_B])
    assert CARD_B in got['payload']['hookSpecificOutput']['additionalContext']
    assert CARD_A not in got['payload']['hookSpecificOutput']['additionalContext']


def test_pause_with_no_waited_cards_says_none(stage, monkeypatch, capsys):
    stage['pending'] = []
    _say(monkeypatch, capsys, 'g Держать релиз зелёным')
    got = _say(monkeypatch, capsys, 'g =')
    assert 'none' in got['payload']['hookSpecificOutput']['additionalContext']
    assert stage['cancelled'] == []


# ————— подъём `g +` —————

def test_resume_without_a_goal_blocks(monkeypatch, capsys):
    got = _say(monkeypatch, capsys, 'g +')
    assert got['payload']['decision'] == 'block' and 'поднимать нечего' in got['payload']['reason']


def test_resume_after_pause_keeps_goal_kind_and_restarts_rounds(stage, monkeypatch, capsys):
    _say(monkeypatch, capsys, 'l Следить за логами')
    _say(monkeypatch, capsys, 'g =')
    got = _say(monkeypatch, capsys, 'g +')
    assert _record()['goal'] == 'Следить за логами' and _record()['kind'] == 'loop'
    assert 'held_at' not in _record()
    assert store.claude_session_goal_round(SID)['state'] == 'go'
    assert 'LOOP' in got['payload']['hookSpecificOutput']['additionalContext']


def test_resume_after_restart_registers_the_new_conversation_id(stage, monkeypatch, capsys):
    """После `/resume` id разговора новый: цель поднимается по процессу и дописывается под новым."""
    store.claude_session_goal_set('Держать релиз зелёным', '', PID, 'goal')
    got = _say(monkeypatch, capsys, 'g +', session_id='fresh-sid')
    assert _record('fresh-sid')['goal'] == 'Держать релиз зелёным'
    assert _record('fresh-sid')['kind'] == 'goal'
    assert 'Держать релиз зелёным' in got['payload']['hookSpecificOutput']['additionalContext']


# ————— хук не держит ход при своей поломке —————

def test_broken_storage_passes_the_message_through(monkeypatch, capsys):
    monkeypatch.setattr(hook, 'claude_session_goal_set',
                        lambda *args, **kw: (_ for _ in ()).throw(OSError('диск')),)
    got = _say(monkeypatch, capsys, 'g Чинить баг')
    assert (got['code'], got['out']) == (0, '') and _record() == {}
    assert 'диск' in got['err']


def test_alarm_failure_does_not_stop_the_goal(monkeypatch, capsys):
    monkeypatch.setattr(hook, 'claude_session_goal_seen',
                        lambda *args, **kw: (_ for _ in ()).throw(RuntimeError('нет файла целей')),)
    got = _say(monkeypatch, capsys, 'g Чинить баг')
    assert got['code'] == 0 and _record()['goal'] == 'Чинить баг'
    assert 'нет файла целей' in got['err']


def test_unparsable_input_is_quiet(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'stdin', io.StringIO('не json'))
    assert (hook.main(), capsys.readouterr().out) == (0, '')
