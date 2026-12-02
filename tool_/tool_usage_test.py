import json
import os

from tool_.tool_usage import (tool_usage_format, tool_usage_key, tool_usage_load, tool_usage_log,
                              tool_usage_probe, tool_usage_stats)

INV = [{'module': 'a_.a_x', 'summary': 'делать икс'}, {'module': 'b_.b_y', 'summary': 'делать игрек'},
       {'module': 'c_.c_z', 'summary': 'делать зет'}, {'module': 'd_.d_w', 'summary': ''}]


def test_key_from_hit_variants():
    assert tool_usage_key({'where': 'dashboard_/dashboard_diff.py'}) == 'dashboard_.dashboard_diff'
    assert tool_usage_key({'module': 'ci_.ci_which', 'where': 'x'}) == 'ci_.ci_which'
    assert tool_usage_key({'where': 'docs/a.md'}) == ''


def test_log_appends_private_file_and_never_raises(tmp_path, monkeypatch):
    path = tmp_path / 'sub' / 'u.jsonl'
    assert tool_usage_log('run', 'cai', str(path), name='a_.a_x', rc=0, sec=1)
    assert tool_usage_log('find', 'cai', str(path), query='q', hits=['a_.a_x'])
    assert oct(os.stat(path).st_mode & 0o777) == '0o600'
    assert [e['kind'] for e in tool_usage_load(str(path))] == ['run', 'find']
    monkeypatch.setenv('TOOL_USAGE_OFF', '1')
    assert tool_usage_log('run', 'cai', str(path), name='x') is False
    monkeypatch.delenv('TOOL_USAGE_OFF')
    assert tool_usage_log('run', 'cai', str(tmp_path)) is False  # каталог вместо файла: не бросает


def test_load_skips_garbage_and_filters_project_and_days(tmp_path):
    path = tmp_path / 'u.jsonl'
    old = json.dumps({'t': 1, 'kind': 'run', 'project': 'cai', 'name': 'old'})
    path.write_text(old + '\nnot json\n[1]\n')
    tool_usage_log('run', 'cai', str(path), name='new')
    tool_usage_log('run', 'other', str(path), name='foreign')
    assert [e['name'] for e in tool_usage_load(str(path), project='cai')] == ['old', 'new']
    assert [e['name'] for e in tool_usage_load(str(path), days=1, project='cai')] == ['new']


def test_stats_counts_runs_find_outcome_and_failures():
    ev = [{'t': 100, 'kind': 'find', 'query': 'икс', 'hits': ['a_.a_x', 'b_.b_y']},
          {'t': 160, 'kind': 'run', 'name': 'a_.a_x', 'rc': 0},
          {'t': 5000, 'kind': 'find', 'query': 'пусто', 'hits': []},
          {'t': 9000, 'kind': 'find', 'query': 'без запуска', 'hits': ['b_.b_y']},
          {'t': 90000, 'kind': 'run', 'name': 'a_.a_x', 'rc': 1}]
    got = tool_usage_stats(ev)
    assert got['finds'] == {'total': 3, 'zero': 1, 'followed': 1}
    assert got['runs'] == [('a_.a_x', 2)] and got['failed'] == [('a_.a_x', 1)]
    assert got['misses'] == ['пусто', 'без запуска'] and got['shown']['b_.b_y'] == 2


def test_idle_diagnosis_splits_three_causes():
    ev = [{'t': 1, 'kind': 'find', 'query': 'q', 'hits': ['b_.b_y']},
          {'t': 2, 'kind': 'run', 'name': 'a_.a_x', 'rc': 0}]
    probe = {'a_.a_x': 1, 'b_.b_y': 2, 'c_.c_z': 0, 'd_.d_w': 0}
    idle = tool_usage_stats(ev, INV, probe)['idle']
    assert idle == {'unfindable': ['c_.c_z', 'd_.d_w'], 'shown_not_run': ['b_.b_y'], 'never_surfaced': []}
    no_probe = tool_usage_stats(ev, INV)['idle']
    assert no_probe['never_surfaced'] == ['c_.c_z', 'd_.d_w']


def test_run_tool_is_never_idle_even_if_unfindable():
    ev = [{'t': 1, 'kind': 'run', 'name': 'c_.c_z', 'rc': 0}]
    assert 'c_.c_z' not in sum(tool_usage_stats(ev, INV, {'c_.c_z': 0})['idle'].values(), [])


def test_probe_ranks_by_own_summary_and_empty_summary_is_unfindable():
    table = {'делать икс': [{'module': 'b_.b_y'}, {'module': 'a_.a_x'}],
             'делать игрек': [], 'делать зет': [{'where': 'c_/c_z.py'}]}
    got = tool_usage_probe(INV, lambda q, n: table[q], limit=2)
    assert got == {'a_.a_x': 2, 'b_.b_y': 0, 'c_.c_z': 1, 'd_.d_w': 0}


def test_format_mentions_causes_and_rate():
    ev = [{'t': 1, 'kind': 'find', 'query': 'q', 'hits': ['a_.a_x']}, {'t': 2, 'kind': 'run', 'name': 'a_.a_x', 'rc': 0}]
    text = tool_usage_format(tool_usage_stats(ev, INV, {'a_.a_x': 1, 'b_.b_y': 0, 'c_.c_z': 1, 'd_.d_w': 1}), total_tools=4)
    assert 'закончились запуском найденного 1 (100%)' in text and 'из 4' in text
    assert 'не находятся даже по своему описанию' in text and 'b_.b_y' in text


def test_find_project_search_writes_find_event(tmp_path, monkeypatch):
    from tool_.tool_find_project import ToolFindProject

    class P(ToolFindProject):
        def roots(self): return []
        def entry(self): return 'bin/zed find'
        def local(self, query, limit): return [{'name': 'x', 'where': 'z_/z_x.py', 'summary': 's', 'score': 9}]

    monkeypatch.setenv('TOOL_USAGE_FILE', str(tmp_path / 'u.jsonl'))
    P().search('сделать иксы')
    event = tool_usage_load(str(tmp_path / 'u.jsonl'))[0]
    assert event['kind'] == 'find' and event['project'] == 'zed' and event['query'] == 'сделать иксы'
    assert 'z_.z_x' in event['hits']


def test_log_is_silent_under_pytest_without_explicit_path(monkeypatch):
    monkeypatch.delenv('TOOL_USAGE_FILE', raising=False)
    assert tool_usage_log('run', 'cai', name='x') is False


def test_probe_leaves_no_journal_and_restores_switch(tmp_path, monkeypatch):
    monkeypatch.setenv('TOOL_USAGE_FILE', str(tmp_path / 'u.jsonl'))
    monkeypatch.delenv('TOOL_USAGE_OFF', raising=False)
    tool_usage_probe(INV[:1], lambda q, n: [tool_usage_log('find', 'cai', query=q)] and [])
    assert not (tmp_path / 'u.jsonl').exists() and 'TOOL_USAGE_OFF' not in os.environ


def test_probe_dedupes_repeated_module_hits():
    hits = [{'module': 'b_.b_y'}, {'module': 'b_.b_y'}, {'module': 'a_.a_x'}]
    assert tool_usage_probe(INV[:1], lambda q, n: hits, limit=2) == {'a_.a_x': 2}
