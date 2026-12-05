"""Тесты `circleci_blame` — офлайн: API и логи подменены, живого CircleCI нет.

Диагноз строится по меткам вывода, и это проверяем на настоящих срезах лога:
behat-блок берётся только после `--- Failed scenarios:` (до метки упоминания
feature — просто комментарии шагов), счёт по строке итога, дедупликация и
обрезки; phpunit — нумерованные тесты и `Failed asserting`; apt — сетевые
строки; метки разбираются по приоритету карты. Плюс карта догадок по
длительности с её границами и разбор пайплайна: в `failed` попадают только
failed/errored/canceled, у deploy лог не спрашивают вовсе.
"""
import pytest

import circleci_.circleci_blame as blame

_BEHAT_LOG = """
Приложение поднято
    Then I see the cart                # features/cart.feature:10
--- Failed scenarios:

    fpm | features/cart.feature:72 (on line 72)
    fpm | features/cart.feature:72
    fpm | features/checkout.feature:14

3 scenarios (1 passed, 2 failed)
"""

_PHPUNIT_LOG = """
There were 3 failures:

1) CartTest::test_total
Failed asserting that 3 matches expected 4.
2) CartTest::test_price
Failed asserting that 19.99 matches expected 20.
3) CartTest::test_flag
Failed asserting that true is false.
Failed asserting that true is false.

FAILURES!
Tests: 10, Assertions: 12, Failures: 3.
"""

_APT_LOG = """
Reading package lists...
E: Failed to fetch https://deb.debian.org/debian/pkg.deb  Could not connect
W: Temporary failure resolving 'deb.debian.org'
"""


def _log_by_number(logs: dict):
    """Подмена `circleci_api_job_log`: лог по номеру джобы, чужие номера — 404."""
    calls = []

    def fetch(slug, job_number, step='', all_steps=False):
        calls.append(job_number)
        if job_number not in logs:
            raise RuntimeError(f'404 job {job_number}')
        return logs[job_number]

    return fetch, calls


# ————— догадка по длительности —————

def test_blame_guess_maps_plain_job_duration_card():
    """Границы карты для обычных джоб: 60 — ещё «встала до сборки», 260 — уже
    «глубже», 500 — «после сборки, тесты»; ровно на границе — следующая зона."""
    assert blame._guess(0, 'app-tests') == 'встала до сборки: конфиг/авторизация'
    assert blame._guess(60, 'app-tests') == 'встала до сборки: конфиг/авторизация'
    assert blame._guess(61, 'app-tests') == 'сборка образа сорвалась на сетевом слое (apt/загрузки)'
    assert blame._guess(259, 'app-tests') == 'сборка образа сорвалась на сетевом слое (apt/загрузки)'
    assert blame._guess(260, 'app-tests') == 'сборка сорвалась глубже (зависимости, скрипты образа)'
    assert blame._guess(499, 'app-tests') == 'сборка сорвалась глубже (зависимости, скрипты образа)'
    assert blame._guess(500, 'app-tests') == 'провал после сборки — тесты'
    assert blame._guess(3600, 'app-tests') == 'провал после сборки — тесты'


def test_blame_guess_maps_deploy_phases():
    """У deploy своя карта минут: до часа — readiness-wait, дальше — rollout."""
    assert blame._guess(30, 'deploy-dev') == 'деплой встал до действий: доступ/контекст кластера'
    assert blame._guess(59, 'deploy-dev') == 'деплой встал до действий: доступ/контекст кластера'
    assert blame._guess(60, 'deploy-dev').startswith('деплой отработал и отменился')
    assert blame._guess(599, 'deploy-dev').startswith('деплой отработал и отменился')
    assert blame._guess(600, 'deploy-dev') == 'деплой висел на rollout-таймауте — смотреть поды стенда'


# ————— длительность джобы —————

def test_blame_seconds_from_job_card(monkeypatch):
    """Карточка джобы с `Z`-временами — целые секунды; без карточки и при
    перепутанных временах — 0, без срыва разбора."""
    monkeypatch.setattr(blame, 'circleci_api_job', lambda job_id: {
        'started_at': '2026-12-05T10:00:00Z', 'stopped_at': '2026-12-05T10:05:30Z'})

    assert blame._seconds('j1') == 330

    monkeypatch.setattr(blame, 'circleci_api_job',
                        lambda job_id: {'started_at': '2026-12-05T10:05:30Z',
                                        'stopped_at': '2026-12-05T10:00:00Z'})
    assert blame._seconds('j1') == 0  # stop раньше start — отрицательной длительности нет

    def _gone(job_id):
        raise RuntimeError('404 jobs/j1')

    monkeypatch.setattr(blame, 'circleci_api_job', _gone)
    assert blame._seconds('j1') == 0  # карточка недоступна — 0, разбор живёт дальше


# ————— разбор behat-блока —————

def test_blame_behat_tally_prefers_summary_line():
    assert blame._behat_tally('36 scenarios (34 passed, 2 failed)') == '2 из 36 сценариев'
    assert blame._behat_tally('behat ran but no summary here') == 'упали сценарии'


def test_blame_behat_scenarios_take_only_block_after_mark():
    """До метки `features/...` — комментарии шагов, не падения; берём блок после
    метки, до строки итога: дедуп, `(on line N)` сохраняется, больше 8 не выписываем."""
    got = blame._behat_scenarios(_BEHAT_LOG)

    assert got == ['features/cart.feature:72 (on line 72)',
                   'features/cart.feature:72',
                   'features/checkout.feature:14']
    assert all('cart.feature:10' not in s for s in got)  # из комментария шага — не берём


def test_blame_behat_scenarios_capped_at_eight():
    block = '\n'.join(f'fpm | features/f{i}.feature:{i}' for i in range(10))
    log = f'--- Failed scenarios:\n\n{block}\n\n10 scenarios (0 passed, 10 failed)\n'

    assert len(blame._behat_scenarios(log)) == 8


# ————— причина провала джобы из лога —————

def test_blame_failure_deploy_does_not_ask_the_log(monkeypatch):
    """У deploy лог короткий и про helm/kubectl — тестовых меток не ждём, не звоним."""
    fetch, calls = _log_by_number({9: _PHPUNIT_LOG})
    monkeypatch.setattr(blame, 'circleci_api_job_log', fetch)

    got = blame.circleci_blame_failure('gh/o/r', 9, 'deploy-dev')

    assert got == {'cause': '', 'evidence': [], 'from_log': False}
    assert calls == []


def test_blame_failure_unreachable_log_is_silent_fallback(monkeypatch):
    def _gone(slug, job_number, step='', all_steps=False):
        raise RuntimeError('404 job')

    monkeypatch.setattr(blame, 'circleci_api_job_log', _gone)

    assert blame.circleci_blame_failure('gh/o/r', 2, 'app-tests') == {
        'cause': '', 'evidence': [], 'from_log': False}


def test_blame_failure_behat_marks_report_scenarios(monkeypatch):
    monkeypatch.setattr(blame, 'circleci_api_job_log',
                        _log_by_number({2: _BEHAT_LOG})[0])

    got = blame.circleci_blame_failure('gh/o/r', 2, 'app-tests')

    assert got['cause'] == 'behat: 2 из 3 сценариев' and got['from_log'] is True
    assert got['evidence'][0] == 'features/cart.feature:72 (on line 72)'


def test_blame_failure_phpunit_collects_tests_capped_at_four(monkeypatch):
    """Evidence phpunit — заголовки `N)` и строки `Failed asserting`: дедуп по
    месту, больше четырёх строк не выписываем."""
    monkeypatch.setattr(blame, 'circleci_api_job_log',
                        _log_by_number({2: _PHPUNIT_LOG})[0])

    got = blame.circleci_blame_failure('gh/o/r', 2, 'phpunit-tests')

    assert got['cause'] == 'phpunit: падения'
    assert got['evidence'] == ['1) CartTest::test_total',
                               'Failed asserting that 3 matches expected 4.',
                               '2) CartTest::test_price',
                               'Failed asserting that 19.99 matches expected 20.']


def test_blame_failure_apt_network_marked(monkeypatch):
    """Сеть при apt видно по `E: Failed to fetch` / `Temporary failure resolving`."""
    monkeypatch.setattr(blame, 'circleci_api_job_log',
                        _log_by_number({1: _APT_LOG})[0])

    got = blame.circleci_blame_failure('gh/o/r', 1, 'build')

    assert got['cause'] == 'сборка: сеть при загрузке пакетов'
    assert got['evidence'] == [_APT_LOG.splitlines()[2], _APT_LOG.splitlines()[3]]


def test_blame_failure_behat_wins_over_phpunit_when_both_marked(monkeypatch):
    """Порядок карты меток — приоритет: behat раньше phpunit, обе метки в логе — виноват behat."""
    log = _PHPUNIT_LOG + '\n' + _BEHAT_LOG
    monkeypatch.setattr(blame, 'circleci_api_job_log', _log_by_number({2: log})[0])

    got = blame.circleci_blame_failure('gh/o/r', 2, 'app-tests')

    assert got['cause'].startswith('behat:')


def test_blame_failure_without_marks_returns_last_lines(monkeypatch):
    """Меток нет — последние непустые строки лога как они есть, пустые не в счёт."""
    log = 'step one\nstep two\n\n   \nstep three\nstep four\n'
    monkeypatch.setattr(blame, 'circleci_api_job_log', _log_by_number({2: log})[0])

    got = blame.circleci_blame_failure('gh/o/r', 2, 'app-tests')

    assert got['cause'] == 'меток нет — последние строки лога'
    assert got['evidence'] == ['step two', 'step three', 'step four']


# ————— разбор последнего пайплайна —————

def _latest(monkeypatch, workflows: dict, number: int = 687, wf_status: str = 'failed') -> dict:
    """Подмена цепочки API: пайплайн с `workflows`, карточки джоб — по 404,
    кроме перечисленных в `cards`; логи — по `logs`."""
    logs = {'app-tests': _BEHAT_LOG, 'setup': _APT_LOG}
    fetch, log_calls = _log_by_number(
        {n: logs[name] for name, n in (('app-tests', 2), ('setup', 1)) if name in logs})
    cards = {'j2': {'started_at': '2026-12-05T10:00:00Z',
                    'stopped_at': '2026-12-05T10:05:30Z'}}

    def card(job_id):
        if job_id not in cards:
            raise RuntimeError(f'404 jobs/{job_id}')
        return cards[job_id]

    monkeypatch.setattr(blame, 'circleci_api_latest_jobs', lambda slug, branch: {
        'number': number, 'state': 'executed', 'revision': 'c' * 40,
        'workflows': {'build-n-deploy': {'status': wf_status, 'jobs': workflows}}})
    monkeypatch.setattr(blame, 'circleci_api_job', card)
    monkeypatch.setattr(blame, 'circleci_api_job_log', fetch)
    monkeypatch.setattr(blame, 'circleci_api_slug', lambda *a: 'gh/o/r')
    return log_calls


def _j(name, status, number, job_id):
    return {name: {'status': status, 'job_number': number, 'id': job_id}}


def test_blame_latest_collects_failed_jobs_with_causes(monkeypatch):
    """В `failed` — только failed/errored/canceled по порядку словаря; к догадке
    по длительности добавляется причина из лога, у deploy лог не спрашивают."""
    log_calls = _latest(monkeypatch, {
        **_j('setup', 'errored', 1, 'j1'),
        **_j('app-tests', 'failed', 2, 'j2'),
        **_j('deploy-dev', 'canceled', 3, 'j3'),
        **_j('docs', 'success', 4, 'j4'),
    })

    got = blame.circleci_blame_latest('gh/o/r', 'dev')

    assert [f['name'] for f in got['failed']] == ['setup', 'app-tests', 'deploy-dev']
    setup, tests, deploy = got['failed']
    assert setup['seconds'] == 0  # карточка недоступна — догадываемся по 0
    assert setup['guess'] == 'встала до сборки: конфиг/авторизация'
    assert setup['cause'] == 'сборка: сеть при загрузке пакетов'
    assert tests['seconds'] == 330 and tests['from_log'] is True
    assert tests['cause'] == 'behat: 2 из 3 сценариев'
    assert deploy['cause'] == '' and deploy['from_log'] is False
    assert deploy['guess'] == 'деплой встал до действий: доступ/контекст кластера'
    assert log_calls == [1, 2]  # deploy (3) — лог не трогали
    assert got['status'] == 'failed'
    assert got['jobs'] == {'setup': 'errored', 'app-tests': 'failed',
                           'deploy-dev': 'canceled', 'docs': 'success'}
    assert got['number'] == 687


def test_blame_latest_success_pipeline_reports_nothing_failed(monkeypatch):
    _latest(monkeypatch, _j('build', 'success', 1, 'j1'), wf_status='success')

    got = blame.circleci_blame_latest('gh/o/r', 'dev')

    assert got['failed'] == [] and got['status'] == 'success'


def test_blame_latest_branch_without_pipelines(monkeypatch):
    monkeypatch.setattr(blame, 'circleci_api_latest_jobs', lambda slug, branch: {})

    assert blame.circleci_blame_latest('gh/o/r', 'dev') == {
        'number': None, 'failed': [], 'jobs': {}}


def test_blame_latest_slug_falls_back_to_git_remote(monkeypatch):
    seen = {}
    monkeypatch.setattr(blame, 'circleci_api_latest_jobs',
                        lambda slug, branch: seen.update(slug=slug, branch=branch) or {})
    monkeypatch.setattr(blame, 'circleci_api_slug', lambda *a: 'gh/o/r')

    blame.circleci_blame_latest('', 'staging')

    assert seen == {'slug': 'gh/o/r', 'branch': 'staging'}


# ————— CLI —————

def test_blame_cli_prints_cause_and_guess_fallback(monkeypatch, capsys):
    """CLI: строка probe первой, затем по джобе; у deploy `cause` пуст — строка
    с догадкой `догадка:` вместо причины из лога."""
    _latest(monkeypatch, {
        **_j('app-tests', 'failed', 2, 'j2'),
        **_j('deploy-dev', 'canceled', 3, 'j3'),
    })
    monkeypatch.setattr(blame, 'circleci_watch_probe',
                        lambda slug, branches: 'dev#687 w=failed')

    blame._cli(['--slug', 'gh/o/r', '--branches', 'dev'])

    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'dev#687 w=failed'
    assert '  dev #687 app-tests: 330с — behat: 2 из 3 сценариев' in out
    assert '      features/cart.feature:72 (on line 72)' in out
    assert ('  dev #687 deploy-dev: 0с — догадка: деплой встал до действий: '
            'доступ/контекст кластера') in out
