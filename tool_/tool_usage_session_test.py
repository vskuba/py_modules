from tool_.tool_usage import tool_usage_log
from tool_.tool_usage_session import tool_usage_session_counts


def test_counts_by_session_from_environment(tmp_path, monkeypatch):
    path = tmp_path / 'u.jsonl'
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 's1')
    tool_usage_log('run', 'cai', str(path), name='a_.a_x', rc=0, sec=1)
    tool_usage_log('run', 'cai', str(path), name='a_.a_x', rc=2, sec=1)
    tool_usage_log('find', 'cai', str(path), query='q', hits=[])
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID')
    tool_usage_log('run', 'cai', str(path), name='b_.b_y', rc=0, sec=1)  # без сессии — ничья
    path.open('a').write('мусор\n')
    assert tool_usage_session_counts(str(path)) == {
        's1': {'runs': 2, 'finds': 1, 'failed': 1, 'tools': {'a_.a_x': 2}}}


def test_missing_journal_is_empty(tmp_path):
    assert tool_usage_session_counts(str(tmp_path / 'нет.jsonl')) == {}


def test_overall_counts_everyone_within_days(tmp_path):
    from tool_.tool_usage_session import tool_usage_session_overall
    path = tmp_path / 'u.jsonl'
    path.write_text('\n'.join([
        '{"t": 1, "kind": "run", "name": "old_.old", "rc": 0}',
        '{"t": 9999999999, "kind": "run", "name": "a_.a_x", "rc": 1, "session": "s1"}',
        '{"t": 9999999999, "kind": "run", "name": "a_.a_x", "rc": 0}',
        '{"t": 9999999999, "kind": "run", "name": "b_.b_y", "rc": 0}',
        '{"t": 9999999999, "kind": "find", "query": "q"}']) + '\n')
    assert tool_usage_session_overall(str(path), days=7) == {
        'runs': 3, 'finds': 1, 'failed': 1, 'tools': {'a_.a_x': 2, 'b_.b_y': 1}, 'days': 7}
