"""Тесты `deploy_proof`: приметы из диффа, поиск приметы в журнале, отчёт — офлайн.

`git` и `docker logs` не зовутся: `subprocess` подставной, диффы и вывод журнала —
текстами. Живьём прогоняется только CLI с готовой `--marker` и `--logs printf`.
"""
import os
import subprocess
import sys
import types
from pathlib import Path

import deploy_.deploy_proof as proof_mod
from deploy_.deploy_proof import (DEPLOY_PROOF_MIN, deploy_proof_format,
                                  deploy_proof_markers, deploy_proof_seen,
                                  deploy_proof_verify)

REPO = Path(__file__).resolve().parents[1]


# ————— литералы строки —————

def test_literals_grabs_both_quote_styles():
    """Обе кавычки собираются по порядку; пустая строка — тоже литерал (пустой)."""
    assert proof_mod._literals('x = "hello world" + \'foo bar\'') == ['hello world', 'foo bar']
    assert proof_mod._literals("'a' + '' + 'bbcc'") == ['a', '', 'bbcc']


def test_literals_without_quotes_or_unterminated_give_nothing():
    """Нет кавычек — нет и примет; незакрытая кавычка — обрыв, а не выдуманный литерал."""
    assert proof_mod._literals('x = compute(1)') == []
    assert proof_mod._literals('x = "abc') == []


def test_literals_naive_parse_stops_at_stray_apostrophe():
    """Наивный разбор (строка правки — не валидный python): апостроф в комментарии глушит остаток."""
    assert proof_mod._literals('# don\'t use "SELECT x" here') == []


# ————— приметы из диффа —————

def test_markers_take_long_literals_from_added_lines_only(monkeypatch):
    """Примета — длинный литерал из **добавленных** строк; удалённые и контекст не в счёт."""
    diff = '\n'.join([
        '--- a/app/worker.py',
        '+++ b/app/worker.py',
        '@@ -1 +1 @@',
        '     context = "unchanged literal"',
        '-    sql = "SELECT old_column FROM gone_table"',
        "+    name = 'tiny'",
        "+    sql = \"SELECT token_id FROM proofs WHERE stage = 'live_round'\"",
    ])
    _git_diffs(monkeypatch, first=diff)
    markers = deploy_proof_markers('.')
    assert markers == ["SELECT token_id FROM proofs WHERE stage = 'live_round'"]


def test_markers_min_length_boundary_and_dedup(monkeypatch):
    """Ровно `DEPLOY_PROOF_MIN` символов — примета, на один короче — нет; повтор не дублируется."""
    edge = '0' * DEPLOY_PROOF_MIN
    diff = '\n'.join([f"+x = '{edge}'", "+y = 'short lit'", f"+z = \"{edge}\""])
    _git_diffs(monkeypatch, first=diff)
    assert deploy_proof_markers('.') == [edge]


def test_markers_gathered_from_all_three_diffs(monkeypatch):
    """Коммит, дерево и индекс — три диффа; приметы собираются со всех, порядок — первой встречи."""
    _git_diffs(monkeypatch, first="+a = 'first marker here'",
               head="+b = 'second marker there'", cached="+a = 'first marker here'")
    assert deploy_proof_markers('.') == ['first marker here', 'second marker there']


def test_markers_empty_when_diff_has_no_literals(monkeypatch):
    """Дифф без литералов — пустой список, а не ошибка: CLI сам скажет «примет нет»."""
    _git_diffs(monkeypatch, first='--- a/x.py\n+++ b/x.py\n@@\n+x = 1')
    assert deploy_proof_markers('.') == []


# ————— примета в журнале —————

def test_seen_counts_lines_and_keeps_first_sample():
    """Счёт по строкам журнала; образец — первая строка, обрезанная до 160 знаков."""
    logs = 'noise\n   SELECT token_id FROM x limit 10\nagain SELECT token_id FROM x more'
    got = deploy_proof_seen('SELECT token_id FROM x', logs)
    assert got['hits'] == 2 and got['sample'].startswith('SELECT token_id')


def test_seen_sample_cut_to_160_chars():
    """Образец-спойлер не раздувает отчёт: 160 знаков и точка."""
    got = deploy_proof_seen('MK', 'MK' + 'x' * 200)
    assert got['hits'] == 1 and len(got['sample']) == 160


def test_seen_marker_absent_is_zero_and_no_sample():
    """Нет в журнале — нули и пустой образец: «не видно вовсе», а не «не проверено»."""
    assert deploy_proof_seen('SELECT new_query', 'nothing here') == \
        {'marker': 'SELECT new_query', 'hits': 0, 'sample': ''}


# ————— сверка по команде журнала —————

def test_verify_searches_stdout_and_stderr_together(monkeypatch):
    """Журнал воркера лезет и в stdout, и в stderr — примета ищется в склейке."""
    seen_cmd = []

    def fake_run(command, **kw):
        seen_cmd.append((command, kw.get('shell')))
        return types.SimpleNamespace(stdout='round start\n',
                                     stderr='... SELECT token_id FROM proofs ...\n',
                                     returncode=0)
    monkeypatch.setattr(proof_mod, 'subprocess', types.SimpleNamespace(run=fake_run))

    report = deploy_proof_verify(['SELECT token_id FROM proofs'], 'ssh host docker logs c')
    assert [one['hits'] for one in report] == [1]
    assert seen_cmd == [('ssh host docker logs c', True)]     # shell — намеренно, кавычки оператора


def test_verify_reports_each_marker_separately(monkeypatch):
    """По каждой примете своя строка: одна бегает, другой не видно — так и посчитано."""
    monkeypatch.setattr(proof_mod, 'subprocess', types.SimpleNamespace(
        run=lambda command, **kw: types.SimpleNamespace(
            stdout='runs SELECT live_pools every tick\n', stderr='', returncode=0)))
    report = deploy_proof_verify(['SELECT live_pools', 'SELECT gone_query'], 'docker logs c')
    assert [(one['marker'], one['hits']) for one in report] == \
        [('SELECT live_pools', 1), ('SELECT gone_query', 0)]


# ————— отчёт словами —————

def test_format_empty_report_doubts_the_diff():
    """Ни одной приметы — отчёт честно сомневается: правка не тронула литералов?"""
    assert 'примет нет' in deploy_proof_format([])


def test_format_running_marker_shows_sample_and_cut_marker():
    """Бегает — галочка, счётчик и строка-образец; сама примета в заголовке режется до 70."""
    text = deploy_proof_format([{'marker': 'M' * 90, 'hits': 3, 'sample': 'log line here'}])
    assert '✓' in text and 'бегает ×3' in text and 'log line here' in text
    assert 'M' * 70 in text and 'M' * 71 not in text


def test_format_missing_marker_is_cross_and_summary_counts():
    """Не видно — крест и прямая формулировка; в сухом остатке счётчик промахов."""
    text = deploy_proof_format([{'marker': 'SELECT q', 'hits': 0, 'sample': ''}])
    assert '✗' in text and 'НЕ ВИДНО' in text
    assert 'примет: 1, не видно: 1' in text and 'живьём' not in text


def test_format_all_seen_closes_with_reassurance():
    """Все приметы на виду — сухая строка заканчивается выводом «новые правила ходят»."""
    text = deploy_proof_format([{'marker': 'SELECT a', 'hits': 1, 'sample': 'x'}])
    assert 'не видно: 0 — новые правила ходят живьём' in text


# ————— CLI без git —————

def test_cli_marker_seen_exits_zero():
    """Дым CLI: готовая примета находится в выводе `--logs` — отчёт и код 0."""
    proc = _cli('--marker', 'HELLO_MARKER', '--logs', 'printf "x HELLO_MARKER y\\n"')
    assert proc.returncode == 0, proc.stderr
    assert 'бегает ×1' in proc.stdout


def test_cli_marker_missing_exits_one():
    """Приметы нет в журнале — «НЕ ВИДНО» и код 1: выкладка ещё не ходит живьём."""
    proc = _cli('--marker', 'HELLO_MARKER', '--logs', 'printf "nothing\\n"')
    assert proc.returncode == 1, proc.stderr
    assert 'НЕ ВИДНО' in proc.stdout


# ————— подставные —————

def _git_diffs(monkeypatch, first='', head='', cached=''):
    """Подставной git: по очереди отдаёт три диффа — против базы, дерево и индекс."""
    texts = iter([first, head, cached])
    monkeypatch.setattr(proof_mod, 'subprocess', types.SimpleNamespace(
        run=lambda args, **kw: types.SimpleNamespace(stdout=next(texts), stderr='',
                                                     returncode=0)))


def _cli(*args):
    """CLI модуля живым процессом, но без git и ssh: только свои приметы и `printf`."""
    return subprocess.run([sys.executable, '-m', 'deploy_.deploy_proof', *args],
                          cwd=REPO, env={**os.environ, 'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
