"""
Тесты общей политики застав (`claude_gate`): протухание памяти, счётчик придирок и
выбор записываемого места — без сети, живых хуков и настоящего `~/.cache`.

Память — обычный json под `tmp_path`, часы — параметром `now`; единственная ветка,
где часы некуда подставить (`claude_gate_forget`), проверяется на свежей записи.
`_git_gate_dir` проверяется под фиктивным git-каталогом в `tmp_path`, а не под
настоящим репозиторием сюиты.
"""
import json

import pytest

from claude_.hook.gate import claude_gate
from claude_.hook.gate.claude_gate import (CLAUDE_GATE_SEEN_FOR, claude_gate_asked,
                                           claude_gate_forget, claude_gate_note,
                                           claude_gate_noted, claude_gate_off,
                                           claude_gate_remember, claude_gate_spot)

NOW = 1_700_000_000.0
KEY = 'session-abc'


@pytest.fixture(autouse=True)
def _no_spot_env(monkeypatch):
    """Никаких клапанов и подмен из окружения хозяина: memory-тесты герметичны."""
    monkeypatch.delenv(claude_gate.CLAUDE_GATE_SPOT_DIR, raising=False)


def test_valve_reads_own_env_name(monkeypatch):
    """Спускной клапан — своя длинная переменная: выставлена — застава молчит."""
    assert claude_gate_off('CLAUDE_GATE_SOMETHING_CHECK_PASS') is False
    monkeypatch.setenv('CLAUDE_GATE_SOMETHING_CHECK_PASS', '1')
    assert claude_gate_off('CLAUDE_GATE_SOMETHING_CHECK_PASS') is True


def test_note_round_trip_keeps_gate_fields(tmp_path):
    """Записанное возвращается полем заставы; `at` ставит память, а не вызывающий."""
    seen = tmp_path / 'seen.json'
    claude_gate_note(KEY, seen, {'web': True}, now=NOW)

    got = claude_gate_noted(KEY, seen, now=NOW)

    assert got['web'] is True and got['at'] == NOW


def test_record_expires_exactly_on_the_day_boundary(tmp_path):
    """Сутки живём, на сутки ровно — протухло: за сессию не мешать, завтра сказать снова."""
    seen = tmp_path / 'seen.json'
    claude_gate_note(KEY, seen, {'asks': 1}, now=NOW)

    assert claude_gate_noted(KEY, seen, now=NOW + CLAUDE_GATE_SEEN_FOR - 1) != {}
    assert claude_gate_noted(KEY, seen, now=NOW + CLAUDE_GATE_SEEN_FOR) == {}
    assert claude_gate_asked(KEY, seen, now=NOW + CLAUDE_GATE_SEEN_FOR) == 0


def test_remember_increments_and_keeps_other_fields(tmp_path):
    """Счётчик на единицу вверх, вердикт обхода под тем же ключом не стёрт."""
    seen = tmp_path / 'seen.json'
    claude_gate_note(KEY, seen, {'web': True}, now=NOW)
    claude_gate_remember(KEY, seen, now=NOW)
    claude_gate_remember(KEY, seen, now=NOW)

    got = claude_gate_noted(KEY, seen, now=NOW)

    assert got['asks'] == 2 and got['web'] is True
    assert claude_gate_asked(KEY, seen, now=NOW) == 2


def test_forget_drops_episode_and_releaves_file_untouched(tmp_path):
    """Забыли эпизод — счётчик сброшен; чужого ключа forget не трогает вовсе."""
    seen = tmp_path / 'seen.json'
    claude_gate_note(KEY, seen, {'asks': 1})
    claude_gate_note('other-key', seen, {'asks': 5})
    claude_gate_forget('missing-key', seen)                       # чужого нет — файл цел

    assert set(claude_gate._load(seen)) == {KEY, 'other-key'}
    claude_gate_forget(KEY, seen)

    assert claude_gate_asked(KEY, seen) == 0
    assert claude_gate_asked('other-key', seen) == 5


def test_broken_memory_reads_empty(tmp_path):
    """Битый json, список вместо словаря, запись не-словарь, `at` мусор — память пуста, не исключение."""
    variants = ['{сломано', '[1, 2]', json.dumps({'a': 'не словарь',
                                                  'b': {'at': 'вчерашний'}})]

    for raw in variants:
        seen = tmp_path / 'seen.json'
        seen.write_text(raw, encoding='utf-8')

        assert claude_gate_noted('a', seen, now=NOW) == {}


def test_note_swallows_unwritable_spot(tmp_path):
    """Каталог закрыт на запись — note молчит, а не роняет хук: проглотить дешевле падения."""
    afile = tmp_path / 'afile'
    afile.write_text('x', encoding='utf-8')

    claude_gate_note(KEY, afile / 'mem.json', {'asks': 1}, now=NOW)     # родить нечего

    assert claude_gate_noted(KEY, afile / 'mem.json', now=NOW) == {}


def test_spot_prefers_named_dir(tmp_path, monkeypatch):
    """Названный `CLAUDE_GATE_SPOT_DIR` — первое место, независимо от места автора."""
    named = tmp_path / 'spot'
    monkeypatch.setenv(claude_gate.CLAUDE_GATE_SPOT_DIR, str(named))

    assert claude_gate_spot(tmp_path / 'sub' / 'mem.json') == named / 'mem.json'


def test_spot_takes_author_place_when_writable(tmp_path):
    """Клапана нет, место автора записываемо — автор и есть, git не трогая."""
    assert claude_gate_spot(tmp_path / 'mem.json') == tmp_path / 'mem.json'


def test_spot_falls_back_into_git_dir(tmp_path, monkeypatch):
    """Домашний каталог закрыт (песочница харнеса) — память уезжает в `.git/claude_gate`."""
    repo = tmp_path / 'repo'
    (repo / '.git').mkdir(parents=True)
    blocked = tmp_path / 'afile'
    blocked.write_text('x', encoding='utf-8')
    monkeypatch.chdir(repo)

    assert claude_gate_spot(blocked / 'mem.json') == repo / '.git' / 'claude_gate' / 'mem.json'


def test_spot_follows_worktree_gitdir_line(tmp_path, monkeypatch):
    """Worktree: `.git` — файл со строкой `gitdir:`; память кладётся в тот каталог, куда он ведёт."""
    main = tmp_path / 'main'
    (main / '.git').mkdir(parents=True)
    work = tmp_path / 'work'
    work.mkdir()
    (work / '.git').write_text(f'gitdir: {main}/.git/worktrees/w1\n', encoding='utf-8')
    blocked = tmp_path / 'afile'
    blocked.write_text('x', encoding='utf-8')
    monkeypatch.chdir(work)

    assert claude_gate_spot(blocked / 'mem.json') == \
        main / '.git' / 'worktrees' / 'w1' / 'claude_gate' / 'mem.json'


def test_spot_returns_author_when_nothing_writable(tmp_path, monkeypatch):
    """Ни клапана, ни записи, ни git — возвращено место автора: решают `_dump`-молчун и застава."""
    blocked = tmp_path / 'afile'
    blocked.write_text('x', encoding='utf-8')
    monkeypatch.chdir(tmp_path)                                   # не git-репозиторий

    assert claude_gate_spot(blocked / 'mem.json') == blocked / 'mem.json'


def test_note_cleans_stale_entries_on_write(tmp_path):
    """Запись чистит протухшее: файл памяти не разрастается пережитыми эпизодами."""
    seen = tmp_path / 'seen.json'
    claude_gate_note('old', seen, {'asks': 1}, now=NOW - CLAUDE_GATE_SEEN_FOR - 1)
    claude_gate_note('fresh', seen, {'asks': 1}, now=NOW)

    assert set(json.loads(seen.read_text(encoding='utf-8'))) == {'fresh'}


def test_writable_touches_nothing(tmp_path):
    """Проба открытием в добавление: содержимое и mtime существующего файла не меняются."""
    spot = tmp_path / 'mem.json'
    spot.write_text('{"keep": 1}', encoding='utf-8')
    before = spot.stat().st_mtime_ns

    assert claude_gate._writable(spot) is True

    assert spot.read_text(encoding='utf-8') == '{"keep": 1}'
    assert spot.stat().st_mtime_ns == before
