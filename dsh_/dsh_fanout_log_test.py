"""Тесты журнала раздачи: повторный `fanout` тех же заданий узнаёт прошлую раздачу."""
from dsh_.dsh_fanout_log import (dsh_fanout_log_print, dsh_fanout_log_read, dsh_fanout_log_same,
                                 dsh_fanout_log_start)

TASKS = [{'text': 'find bounties', 'title': 'a'}, {'text': 'find gigs', 'title': 'b'}]


def _start(out_dir, tasks):
    for index, task in enumerate(tasks):
        dsh_fanout_log_start(str(out_dir), index, {'session': f'continuous-{index}'}, task['title'], task['text'])


def test_start_writes_task_print(tmp_path):
    _start(tmp_path, TASKS)
    rows = dsh_fanout_log_read(str(tmp_path))
    assert [row['task'] for row in rows] == [dsh_fanout_log_print('find bounties'), dsh_fanout_log_print('find gigs')]
    assert all(row['state'] == 'running' for row in rows)


def test_same_tasks_are_recognized(tmp_path):
    _start(tmp_path, TASKS)
    assert dsh_fanout_log_same(str(tmp_path), [dict(task) for task in TASKS])


def test_changed_task_is_a_new_run(tmp_path):
    _start(tmp_path, TASKS)
    assert not dsh_fanout_log_same(str(tmp_path), [TASKS[0], {'text': 'find other gigs', 'title': 'b'}])
    assert not dsh_fanout_log_same(str(tmp_path), TASKS[:1])


def test_empty_dir_and_old_log_without_print(tmp_path):
    assert not dsh_fanout_log_same(str(tmp_path), TASKS)
    (tmp_path / 'fanout.json').write_text('{"tasks": [{"session": "s", "state": "running"}]}', encoding='utf-8')
    assert not dsh_fanout_log_same(str(tmp_path), TASKS[:1])
