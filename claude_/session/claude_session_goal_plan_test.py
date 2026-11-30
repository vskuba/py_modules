"""Тесты плана Goal: дерево узлов, выбор шага, вопросы на узлах, реестр, ретроспектива и циклы.

Файл плана — во временном каталоге; настоящий `~/.cache` не трогается.
"""
import pytest

import claude_.session.claude_session_goal_plan as plan

SID = 'test-plan'


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(plan, 'CLAUDE_SESSION_GOAL_NOTES', str(tmp_path))
    return tmp_path


def test_empty_plan_asks_to_build_one():
    assert plan.claude_session_goal_plan_next(SID)['state'] == 'empty'
    assert plan.claude_session_goal_plan_summary(SID) == {}


def test_numbering_is_a_tree():
    assert plan.claude_session_goal_plan_add(SID, '-', 'A') == '1'
    assert plan.claude_session_goal_plan_add(SID, '', 'B') == '2'
    assert plan.claude_session_goal_plan_add(SID, '2', 'B1') == '2.1'
    assert plan.claude_session_goal_plan_add(SID, '2', 'B2') == '2.2'
    assert plan.claude_session_goal_plan_add(SID, '2.2', 'B2a') == '2.2.1'


def test_add_under_missing_parent_fails():
    with pytest.raises(ValueError):
        plan.claude_session_goal_plan_add(SID, '7', 'x')


def test_next_takes_leaf_and_doing_first():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '-', 'B')
    plan.claude_session_goal_plan_add(SID, '1', 'A1')
    assert plan.claude_session_goal_plan_next(SID)['node'] == '1.1'
    plan.claude_session_goal_plan_set(SID, '2', 'doing')
    assert plan.claude_session_goal_plan_next(SID)['node'] == '2'


def test_numbers_sort_as_numbers():
    for _ in range(10):
        plan.claude_session_goal_plan_add(SID, '-', 'x')
    plan.claude_session_goal_plan_set(SID, '10', 'doing')
    plan.claude_session_goal_plan_set(SID, '9', 'doing')
    assert plan.claude_session_goal_plan_next(SID)['node'] == '9'


def test_dead_branch_is_skipped():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '1', 'A1')
    plan.claude_session_goal_plan_add(SID, '-', 'B')
    plan.claude_session_goal_plan_set(SID, '1', 'dead', 'нужна верификация')
    step = plan.claude_session_goal_plan_next(SID)
    assert step['node'] == '2'


def test_question_holds_only_its_node():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '-', 'B')
    plan.claude_session_goal_plan_ask(SID, '1', 'от чьего имени?')
    step = plan.claude_session_goal_plan_next(SID)
    assert step['state'] == 'node' and step['node'] == '2'
    assert step['asks'] == ['1: от чьего имени?']


def test_wait_when_every_open_step_asks():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '-', 'B')
    plan.claude_session_goal_plan_ask(SID, '1', 'q1')
    plan.claude_session_goal_plan_set(SID, '2', 'done')
    assert plan.claude_session_goal_plan_next(SID)['state'] == 'wait'


def test_answer_clears_question():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_ask(SID, '1', 'q')
    plan.claude_session_goal_plan_set(SID, '1', 'doing', 'answer: да')
    node = plan.claude_session_goal_plan_get(SID)['nodes']['1']
    assert 'ask' not in node and node['why'] == 'answer: да'
    assert plan.claude_session_goal_plan_next(SID)['node'] == '1'


def test_parent_with_open_children_is_not_a_step():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '1', 'A1')
    plan.claude_session_goal_plan_set(SID, '1.1', 'done')
    assert plan.claude_session_goal_plan_next(SID)['node'] == '1'


def test_retro_when_plan_exhausted():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_set(SID, '1', 'done')
    assert plan.claude_session_goal_plan_next(SID)['state'] == 'retro'


def test_bad_state_fails():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    with pytest.raises(ValueError):
        plan.claude_session_goal_plan_set(SID, '1', 'maybe')
    with pytest.raises(ValueError):
        plan.claude_session_goal_plan_set(SID, '5', 'done')


def test_tried_registry_normalizes_key():
    assert plan.claude_session_goal_plan_tried(SID, 'Toloka:регистрация') == 'NEW'
    plan.claude_session_goal_plan_tried(SID, 'Toloka:регистрация', 'нужен паспорт')
    assert plan.claude_session_goal_plan_tried(SID, '  toloka:РЕГИСТРАЦИЯ ') == 'цикл 1: нужен паспорт'


def test_retro_archives_plan_and_keeps_memory():
    plan.claude_session_goal_plan_field(SID, 'criterion', '$5 на счёте')
    plan.claude_session_goal_plan_add(SID, '-', 'Микрозадачи')
    plan.claude_session_goal_plan_set(SID, '1', 'dead', 'верификация')
    plan.claude_session_goal_plan_tried(SID, 'toloka:регистрация', 'паспорт')
    assert plan.claude_session_goal_plan_retro(SID, 'микрозадачи — тупик') == 2
    state = plan.claude_session_goal_plan_get(SID)
    assert state['nodes'] == {} and state['cycle'] == 2 and state['criterion'] == '$5 на счёте'
    assert state['retros'][0]['dead'] == ['Микрозадачи — верификация']
    assert 'toloka:регистрация' in state['tried']
    assert plan.claude_session_goal_plan_next(SID)['state'] == 'empty'
    shown = plan.claude_session_goal_plan_show(SID)
    assert 'Микрозадачи — верификация' in shown and 'toloka:регистрация' in shown


def test_summary_counts_and_asks():
    plan.claude_session_goal_plan_field(SID, 'progress', '$0 / $5')
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    plan.claude_session_goal_plan_add(SID, '-', 'B')
    plan.claude_session_goal_plan_set(SID, '1', 'doing')
    plan.claude_session_goal_plan_ask(SID, '2', 'q')
    summary = plan.claude_session_goal_plan_summary(SID)
    assert summary['progress'] == '$0 / $5' and summary['doing'] == ['1 A']
    assert summary['counts']['doing'] == 1 and summary['asks'] == ['2: q']


def test_field_rejects_unknown():
    with pytest.raises(ValueError):
        plan.claude_session_goal_plan_field(SID, 'budget', 'x')


def test_broken_file_reads_as_empty(sandbox):
    (sandbox / f'{SID}.plan.json').write_text('{broken', encoding='utf-8')
    assert plan.claude_session_goal_plan_next(SID)['state'] == 'empty'


def test_step_without_progress_goes_stale():
    plan.claude_session_goal_plan_add(SID, '-', 'Пассивное наблюдение')
    for _ in range(plan.CLAUDE_SESSION_GOAL_PLAN_STALE):
        assert plan.claude_session_goal_plan_next(SID, count=True)['state'] == 'node'
    step = plan.claude_session_goal_plan_next(SID, count=True)
    assert step['state'] == 'stale' and step['node'] == '1'


def test_lookup_without_count_never_stales():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    for _ in range(plan.CLAUDE_SESSION_GOAL_PLAN_STALE + 2):
        assert plan.claude_session_goal_plan_next(SID)['state'] == 'node'


def test_state_change_resets_rounds():
    plan.claude_session_goal_plan_add(SID, '-', 'A')
    for _ in range(plan.CLAUDE_SESSION_GOAL_PLAN_STALE):
        plan.claude_session_goal_plan_next(SID, count=True)
    plan.claude_session_goal_plan_set(SID, '1', 'doing', 'started')
    assert plan.claude_session_goal_plan_next(SID, count=True)['state'] == 'node'
    plan.claude_session_goal_plan_set(SID, '1', 'doing', 'same state again')
    for _ in range(plan.CLAUDE_SESSION_GOAL_PLAN_STALE):
        plan.claude_session_goal_plan_next(SID, count=True)
    assert plan.claude_session_goal_plan_next(SID, count=True)['state'] == 'stale'
