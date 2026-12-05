"""Тест growth-модуля: слабые запросы, сироты, предложения строк — всё без живой модели."""
import json
from pathlib import Path

import pytest

import tool_.tool_find as tool_find_mod
from tool_.tool_find_grow import (tool_find_grow, tool_find_grow_orphans,
                                  tool_find_grow_propose, tool_find_grow_text,
                                  tool_find_grow_vocab, tool_find_grow_weak)

REPO = Path(__file__).resolve().parents[1]
QUERY = 'переписать канцелярит попроще'


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch, tmp_path):
    """Никаких внешних корней, чужого журнала и рабочего каталога за окном."""
    monkeypatch.delenv('TOOL_FIND_ROOTS', raising=False)
    monkeypatch.setenv('TOOL_USAGE_OFF', '1')
    monkeypatch.chdir(tmp_path)
    tool_find_mod._synonym_groups.cache_clear()


def _journal(tmp_path, events):
    journal = tmp_path / 'usage.jsonl'
    journal.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n',
                       encoding='utf-8')
    return journal


def test_weak_unique_newest_first(tmp_path):
    """Слабые find-запросы: свежие впереди, повторы по регистру сняты."""
    journal = _journal(tmp_path, [
        {'t': 100, 'kind': 'find', 'query': 'Закрыть Браузер', 'hits': [], 'n': 1, 'weak': True},
        {'t': 300, 'kind': 'find', 'query': 'закрыть браузер', 'hits': [], 'n': 1, 'weak': True},
        {'t': 200, 'kind': 'find', 'query': 'сильный запрос', 'hits': [], 'n': 9},
        {'t': 250, 'kind': 'run', 'name': 'что-то', 'weak': True},
        {'t': 400, 'kind': 'find', 'query': '   ', 'weak': True},
    ])
    assert tool_find_grow_weak(path=str(journal)) == ['закрыть браузер']


def test_orphans_length_stops_and_stem_forms():
    """Сироты: не пустяковые слова, не знакомые формы; частицы и хвосты отброшены."""
    vocab = set()
    for word in ('вкладка', 'browser', 'закрыть'):
        vocab.add(word)
        vocab.add(tool_find_mod._stem(word))
    got = tool_find_grow_orphans('закрыть вкладку единорога как чтобы через это mcp', vocab)
    assert got == ['единорога']


def test_propose_drops_words_not_in_list():
    """Что чего нет в подсунутом списке слов — в строку не попадает."""
    proposal = tool_find_grow_propose(
        QUERY, call=lambda system, prompt: '{"канцелярит": ["понятным", "дюжабракс"]}',
        root=REPO)
    assert proposal is not None
    assert proposal['lines'] == ['канцелярит; понятным']


def test_propose_none_when_ranking_unchanged(tmp_path):
    """Строка, не сдвинувшая ни покрытие, ни первого инструмента, — предложения нет."""
    (tmp_path / 'ns_').mkdir()
    (tmp_path / 'ns_' / 'a.py').write_text(
        'def show():\n    """Показать расписание и список."""\n    return None\n',
        encoding='utf-8')
    (tmp_path / 'ns_' / 'b.py').write_text(
        'def files():\n    """Файлы и список."""\n    return None\n', encoding='utf-8')
    asked = []

    def call(system, prompt):
        asked.append(prompt)
        return '{"единорог": ["файлы"]}'

    assert tool_find_grow_propose('расписание список единорог', call=call,
                                  root=tmp_path) is None
    assert asked and 'единорог' in asked[0] and 'файлы' in asked[0]


def test_synonyms_state_restored(tmp_path, monkeypatch):
    """После propose — хоть с вызовом, хоть со сбоем — файл, константа и кэш на месте."""
    sentinel = tmp_path / 'synonyms.txt'
    sentinel.write_text('зюкзюк; тестовыймаркер\n', encoding='utf-8')
    monkeypatch.setattr(tool_find_mod, 'TOOL_FIND_SYNONYMS_FILE', sentinel)

    def boom(system, prompt):
        raise ConnectionError('gx10 лёг')

    with pytest.raises(ConnectionError):
        tool_find_grow_propose(QUERY, call=boom, root=REPO)
    assert tool_find_mod.TOOL_FIND_SYNONYMS_FILE == sentinel

    before = sentinel.read_bytes()
    proposal = tool_find_grow_propose(QUERY, call=lambda system, prompt: '{"канцелярит": ["понятным"]}',
                                      root=REPO)
    assert proposal is not None
    assert tool_find_mod.TOOL_FIND_SYNONYMS_FILE == sentinel
    assert sentinel.read_bytes() == before
    assert any('зюкзюк' in group for group in tool_find_mod._synonym_groups())


def test_live_proposal_moves_text_humanize_first():
    """Живая опись: подобранная строка выводит text_humanize первым на слабом запросе."""
    proposal = tool_find_grow_propose(
        QUERY, call=lambda system, prompt: '{"канцелярит": ["понятным", "человеческим"]}',
        root=REPO)
    assert proposal is not None
    assert 'text_humanize' in proposal['after']['top']
    assert proposal['after']['coverage'] > proposal['before']['coverage']
    assert proposal['lines'] == ['канцелярит; понятным; человеческим']


def test_text_lists_lines_and_hint():
    """Печать: покрытие в процентах, новый первый, годные строки и напоминание про файл."""
    out = tool_find_grow_text([{'query': QUERY,
                                'before': {'coverage': 1 / 3, 'top': 'docs/web_links.md'},
                                'after': {'coverage': 0.71, 'top': 'text_humanize'},
                                'lines': ['канцелярит; человеческим; понятным']}])
    assert '33% → 71%' in out
    assert 'первым: text_humanize (было docs/web_links.md)' in out
    assert '  + канцелярит; человеческим; понятным' in out
    assert 'tool_find_synonyms.txt' in out and 'не правится' in out


def test_grow_walks_journal(tmp_path, monkeypatch):
    """Прогон по журналу: каждый слабый запрос доходит до модели, молчание — пуст список."""
    journal = _journal(tmp_path, [
        {'t': 100, 'kind': 'find', 'query': QUERY, 'hits': [], 'n': 3, 'best': 0.33, 'weak': True},
    ])
    monkeypatch.setenv('TOOL_USAGE_FILE', str(journal))
    asked = []

    def call(system, prompt):
        asked.append(prompt)
        return '{}'

    assert tool_find_grow(call=call, root=REPO) == []
    assert asked and 'канцелярит' in asked[0]
