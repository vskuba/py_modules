"""Тесты памяти целей: ключ сущности, запись и слияние похожих, поиск по смыслу, словам и ключу.

Модель подменена: вектор — мешок слов по словарю ниже, так тест не зависит от весов и
окружения fastembed. Файл базы — во временном каталоге.
"""
import numpy
import pytest

import claude_.session.claude_session_goal_memory as memory

WORDS = ['bounty', 'scam', 'payout', 'kyc', 'passport', 'answer', 'register', 'borscht']


def fake_embed(texts):
    vectors = []
    for text in texts:
        vector = numpy.array([1.0 if word in text.lower() else 0.0 for word in WORDS] + [0.05], dtype=numpy.float32)
        vectors.append(vector / numpy.linalg.norm(vector))
    return vectors


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, 'CLAUDE_SESSION_GOAL_MEMORY_DB', str(tmp_path / 'memory.sqlite'))
    monkeypatch.setattr(memory, '_claude_session_goal_memory_embed', fake_embed)
    return tmp_path


@pytest.mark.parametrize('raw, key', [
    ('https://www.Bounty-X.com/join?ref=1', 'bounty-x.com'),
    ('bounty-x.com', 'bounty-x.com'),
    ('-', ''),
    ('', ''),
    ('  Toloka   App ', 'toloka app'),
])
def test_key_normalizes_domains(raw, key):
    assert memory.claude_session_goal_memory_key(raw) == key


def test_check_by_exact_key():
    memory.claude_session_goal_memory_add('https://bounty-x.com/a', 'fact', 'bounty scam, no payout', 'Scam, Bounty')
    rows = memory.claude_session_goal_memory_check('www.bounty-x.com')
    assert len(rows) == 1 and rows[0]['tags'] == 'scam,bounty'
    assert memory.claude_session_goal_memory_check('other.com') == []


def test_similar_record_merges_and_keeps_goal():
    first = memory.claude_session_goal_memory_add('bounty-x.com', 'fact', 'bounty scam payout', 'scam', goal='$5')
    second = memory.claude_session_goal_memory_add('bounty-x.com', 'fact', 'bounty scam, payout never', 'fake')
    assert first['state'] == 'new' and second == {'id': first['id'], 'state': 'merged'}
    row = memory.claude_session_goal_memory_check('bounty-x.com')[0]
    assert row['goal'] == '$5' and row['tags'] == 'scam,fake' and row['hits'] == 1
    assert row['text'] == 'bounty scam, payout never'


def test_different_key_is_a_new_record():
    memory.claude_session_goal_memory_add('a.com', 'fact', 'bounty scam')
    assert memory.claude_session_goal_memory_add('b.com', 'fact', 'bounty scam')['state'] == 'new'


def test_search_by_meaning_and_threshold():
    memory.claude_session_goal_memory_add('-', 'lesson', 'kyc passport needed', 'kyc')
    memory.claude_session_goal_memory_add('-', 'answer', 'do not register for me', 'register')
    found = memory.claude_session_goal_memory_search('they ask kyc passport')
    assert [row['kind'] for row in found] == ['lesson']
    assert memory.claude_session_goal_memory_search('borscht recipe') == []


def test_search_kind_filter():
    memory.claude_session_goal_memory_add('-', 'lesson', 'register needs kyc')
    memory.claude_session_goal_memory_add('-', 'answer', 'register only with my ok')
    found = memory.claude_session_goal_memory_search('register', kind='answer')
    assert [row['kind'] for row in found] == ['answer']


def test_key_in_query_lifts_the_record():
    memory.claude_session_goal_memory_add('bounty-x.com', 'fact', 'scam')
    memory.claude_session_goal_memory_add('-', 'lesson', 'scam sites everywhere')
    found = memory.claude_session_goal_memory_search('is bounty-x.com a scam')
    assert found[0]['key'] == 'bounty-x.com'


def test_word_prefix_match_adds_score(sandbox):
    memory.claude_session_goal_memory_add('-', 'lesson', 'registration needs a passport', 'kyc')
    db = memory._claude_session_goal_memory_db()
    assert memory._claude_session_goal_memory_words(db, 'registering') == {1}


def test_everything_lowercase():
    memory.claude_session_goal_memory_add('Bounty-X.com', 'fact', 'FAKE Bounty  Site', 'SCAM', goal='Earn 5 USD')
    row = memory.claude_session_goal_memory_check('BOUNTY-X.COM')[0]
    assert (row['text'], row['tags'], row['goal']) == ('fake bounty site', 'scam', 'earn 5 usd')
    assert memory.claude_session_goal_memory_search('IS BOUNTY-X.COM A SCAM')[0]['key'] == 'bounty-x.com'


@pytest.mark.parametrize('field', ['text', 'tags', 'goal', 'key'])
def test_cyrillic_is_rejected(field):
    values = {'key': '-', 'text': 'fake site', 'tags': 'scam', 'goal': ''}
    values[field] = 'фейк'
    with pytest.raises(ValueError):
        memory.claude_session_goal_memory_add(values['key'], 'fact', values['text'], values['tags'], values['goal'])


def test_cyrillic_query_is_rejected():
    with pytest.raises(ValueError):
        memory.claude_session_goal_memory_search('сайт фейк')


def test_forget_and_recent():
    number = memory.claude_session_goal_memory_add('-', 'lesson', 'kyc')['id']
    assert len(memory.claude_session_goal_memory_recent()) == 1
    assert memory.claude_session_goal_memory_forget(number) is True
    assert memory.claude_session_goal_memory_forget(number) is False
    assert memory.claude_session_goal_memory_recent() == []


def test_bad_kind_and_empty_text_fail():
    with pytest.raises(ValueError):
        memory.claude_session_goal_memory_add('-', 'rumor', 'x')
    with pytest.raises(ValueError):
        memory.claude_session_goal_memory_add('-', 'fact', '  ')
