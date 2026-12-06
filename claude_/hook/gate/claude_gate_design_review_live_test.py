"""
Тесты заставы живой приёмки вёрстки (`claude_gate_design_review_live`): правка после
кадра, два вопроса на эпизод и распознавание веб-проекта — на фиктивном транскрипте
в `tmp_path`, без браузера, сети и живой памяти хозяина.

Память — файл под `tmp_path`; часы настоящие, проверки протухания живут в
`claude_gate_test.py`.
"""
import json

import pytest

from claude_.hook.gate import claude_gate
from claude_.hook.gate import claude_gate_design_review_live as gate
from claude_.hook.gate.claude_gate_design_review_live import (
    claude_gate_design_review_live, claude_gate_design_review_live_edits,
    claude_gate_design_review_live_format, _is_layout, _web_project)

PASS = 'CLAUDE_GATE_DESIGN_REVIEW_LIVE_PASS'
SESSION = 'sess-live-1'


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """Ни клапана, ни подмены места памяти из окружения хозяина."""
    monkeypatch.delenv(PASS, raising=False)
    monkeypatch.delenv(claude_gate.CLAUDE_GATE_SPOT_DIR, raising=False)


def test_edits_are_counted_since_the_last_shot():
    """Кадр снимает подозрение со всего, что было до него; после кадра отсчёт заново."""
    rows = [_call('Edit', 'site/index.html'), _shot(), _call('Edit', 'site/style.css')]

    assert claude_gate_design_review_live_edits('', rows=rows) == ['site/style.css']


def test_shots_recognized_in_both_forms():
    """Кадр — и `mcp__playwright__browser_take_screenshot`, и питоновская съёмка с `shot=`/`--shot`."""
    for shot in (_call('mcp__playwright__browser_take_screenshot'),
                 _call('Bash', command='python -m web_.web_shot site.html --out /tmp/k.png'),
                 _call('Bash', command='python -m x web_drive_eval(page, shot="/tmp/k.png")'),
                 _call('Bash', command='python -m web_.web_shot_page site.html')):
        rows = [_call('Edit', 'site/index.html'), shot]
        assert claude_gate_design_review_live_edits('', rows=rows) == [], shot


def test_plain_drive_is_not_a_shot():
    """Дамп DOM и просмотр старого кадра кадром не считаются — иначе застава формальна."""
    for command in ('python -m web_.web_drive http://127.0.0.1:8000',
                    f'python -m image_.image_show {"/tmp/k.png"}',
                    'cat /tmp/k.png'):
        rows = [_call('Edit', 'site/index.html'), _call('Bash', command=command)]
        assert claude_gate_design_review_live_edits('', rows=rows) == ['site/index.html'], command


def test_edits_deduped_and_prose_skipped():
    """Повтор в один файл — одна правка; `.py` и `.md` вёрсткой не считаются."""
    rows = [_call('Edit', 'site/index.html'), _call('Edit', 'site/index.html'),
            _call('Write', 'srv/api.py'), _call('Edit', 'docs/ui.md')]

    assert claude_gate_design_review_live_edits('', rows=rows) == ['site/index.html']


def test_layout_either_by_suffix_or_by_marker_inside_project(tmp_path):
    """Вёрстка — либо по расширению, либо по каталогу-маркеру внутри проекта."""
    assert _is_layout('x/index.HTML') is True
    assert _is_layout('x/app.php') is False
    assert _is_layout(str(tmp_path / 'static' / 'app.php'), root=tmp_path) is True
    assert _is_layout(str(tmp_path / 'srv' / 'app.php'), root=tmp_path) is False


def test_layout_marker_ignored_outside_the_project(tmp_path):
    """⚠ Проект в `/var/www/<имя>`: маркер ведущего каталога не должен обращать php-выкладку в вёрстку."""
    assert _is_layout('/var/www/site/app.php', root='/elsewhere') is False


def test_gate_blocks_two_times_then_releases_and_forgets(tmp_path):
    """Два вопроса на эпизод: третий ход отпущен «держать нечем», а память стерта — новый кадр начнёт заново."""
    seen = tmp_path / 'seen.json'
    transcript = _transcript(tmp_path, [_call('Edit', 'site/index.html')])
    got = [claude_gate_design_review_live(transcript, SESSION, seen_path=seen, root=tmp_path)
           for _ in range(4)]

    assert [one['block'] for one in got] == [True, True, False, True]
    assert 'придирок 2 из 2' in got[2]['why'] and got[2]['found'] == ['site/index.html']
    assert claude_gate.claude_gate_asked(SESSION, seen) == 1      # после четвертого


def test_no_layout_edits_clears_episode(tmp_path):
    """Вёрстку не трогали — эпизод не держим и вчерашний счётчик забываем."""
    seen = tmp_path / 'seen.json'
    claude_gate.claude_gate_note(SESSION, seen, {'asks': 1})
    transcript = _transcript(tmp_path, [_call('Edit', 'srv/api.py')])

    verdict = claude_gate_design_review_live(transcript, SESSION, seen_path=seen, root=tmp_path)

    assert verdict['block'] is False and verdict['why'] == 'правок вёрстки после кадра нет'
    assert claude_gate.claude_gate_asked(SESSION, seen) == 0


def test_unwritable_memory_releases_the_turn(tmp_path, monkeypatch):
    """⚠ Память не пишется — застава отпускает: `Stop` без счёта — замкнутый круг возврата хода."""
    afile = tmp_path / 'afile'
    afile.write_text('x', encoding='utf-8')
    monkeypatch.chdir(tmp_path)                                   # ни git, ни домашней памяти
    transcript = _transcript(tmp_path, [_call('Edit', 'site/index.html')])

    verdict = claude_gate_design_review_live(transcript, SESSION,
                                            seen_path=afile / 'seen.json', root=tmp_path)

    assert verdict['block'] is False and 'не пишется' in verdict['why']


def test_format_lists_files_with_cap():
    """В замечании — тронутые файлы (первые шесть) и прямой вызов съёмки кадра."""
    found = [f'site/шаблон_{i}.html' for i in range(7)]
    text = claude_gate_design_review_live_format({'block': True, 'found': found, 'why': ''})

    assert 'СТОП' in text and found[5] in text and found[6] not in text
    assert '… и ещё 1' in text and 'web_shot' in text


def test_web_project_by_marker_dir_and_cached_for_a_day(tmp_path):
    """`static/` в дереве — веб; вердикт в памяти на сутки, даже когда каталог уже убрали."""
    seen = tmp_path / 'web.json'
    (tmp_path / 'static').mkdir()

    assert _web_project(tmp_path, seen_path=seen) is True

    (tmp_path / 'static').rmdir()
    assert _web_project(tmp_path, seen_path=seen) is True         # память, не обход
    assert _web_project(tmp_path, seen_path=tmp_path / 'fresh.json') is False


def test_web_project_python_only_is_quiet(tmp_path):
    """Чистый питон без статики — застава отходит, вердикт тоже запоминается."""
    seen = tmp_path / 'web.json'
    (tmp_path / 'srv.py').write_text('x = 1\n', encoding='utf-8')

    assert _web_project(tmp_path, seen_path=seen) is False
    assert _web_project(tmp_path, seen_path=seen) is False
    assert json.loads(seen.read_text(encoding='utf-8'))[str(tmp_path.resolve())]['web'] is False


def test_web_project_walk_depth_and_symlink_limits(tmp_path):
    """Обход ограничен вглубь и не ходит по симлинкам: маркер глубже четвёртого этажа — не находка."""
    deep = tmp_path / 'a' / 'b' / 'c' / 'd' / 'static'
    deep.mkdir(parents=True)
    assert _web_project(tmp_path, seen_path=tmp_path / 'w1.json') is False

    side = tmp_path / 'side' / 'static'
    side.mkdir(parents=True)
    link = tmp_path / 'link'
    link.symlink_to(tmp_path / 'side', target_is_directory=True)
    other = tmp_path / 'proj'
    other.mkdir()
    (other / 'link').symlink_to(link, target_is_directory=True)

    assert _web_project(other, seen_path=tmp_path / 'w2.json') is False


def test_web_project_missing_dir_is_quiet(tmp_path):
    """Каталога нет — не веб: хук не падает на пропавшем `cwd`."""
    assert _web_project(tmp_path / 'nope', seen_path=tmp_path / 'w.json') is False


def test_valve_short_circuits_before_the_journal(monkeypatch):
    """Клапан в `main` до чтения транскрипта: снятая застава не поднимает хвост `.jsonl`."""
    monkeypatch.setenv(PASS, '1')
    monkeypatch.setattr(gate, 'claude_hook_stop_run', _never)

    assert gate.main() == 0


def test_look_passes_without_transcript():
    """Обвязка без пути журнала молчит: гадать о транскрипте застава не вправе."""
    assert gate._look({'session_id': SESSION}) == ''


# --- Приватные: ниже всех публичных (code_rules.md, §3) -----------------------

def _call(name, path=None, command=None):
    """Строка транскрипта Claude Code: правка, `Bash` или кадр."""
    tool_input = {}
    if path is not None:
        tool_input['file_path'] = str(path)
    if command is not None:
        tool_input['command'] = command

    return {'timestamp': '2026-01-01T00:00:00.000Z',
            'message': {'content': [{'type': 'tool_use', 'name': name, 'input': tool_input}]}}


def _shot():
    return _call('mcp__playwright__browser_take_screenshot')


def _transcript(tmp_path, rows):
    spot = tmp_path / 'transcript.jsonl'
    spot.write_text('\n'.join(json.dumps(one) for one in rows) + '\n', encoding='utf-8')
    return str(spot)


def _never(*args, **kwargs):
    raise AssertionError('снятая застава не обязана читать журнал')
