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
