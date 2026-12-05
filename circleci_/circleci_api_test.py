"""Тесты `circleci_api_pipeline` — офлайн: подменён `circleci_api_get`, HTTP не трогается.

Ценность поиска пайплайна в двух ловушках, их и проверяем: теговый пайплайн
фильтром `branch=` не отдаётся (у него пустая ветка и имя в `vcs.tag`), и
фильтр по ветке доверять нельзя — сравниваем на месте. Сюда же цепочка
`circleci_api_latest_jobs`, которая ищет этим же поиском.
"""
import io
import urllib.error

import pytest

import circleci_.circleci_api as api

_SLUG = 'gh/BlackrockM/app'
_PIPE_URL = f'project/{_SLUG}/pipeline'
_TAG_PIPE = {'id': 'pipe-687', 'number': 687, 'state': 'executed',
             'vcs': {'tag': 'v3.1.72', 'revision': 'a' * 40}}
_MASTER_PIPE = {'id': 'pipe-686', 'number': 686, 'state': 'executed',
                'vcs': {'branch': 'master', 'revision': 'b' * 40}}


class _Get:
    """`circleci_api_get` из очереди ответов на path: вызовы записаны, дальше — пусто."""

    def __init__(self, **responses):
        self.responses = {path: list(items) for path, items in responses.items()}
        self.calls = []

    def __call__(self, path, params=None, **over):
        self.calls.append({**(params or {}), '_path': path})
        queue = self.responses.get(path, [])
        return queue.pop(0) if queue else {'items': []}

    def branches(self) -> list:
        """Какие `branch` уходили в запросы списков пайплайнов — по порядку."""
        return [c.get('branch') for c in self.calls if c['_path'] == _PIPE_URL]


def test_pipeline_by_tag_repeats_request_without_filter(monkeypatch):
    """С фильтром по тегу API отдал чужие пайплайны — второй заход без фильтра."""
    got = _Get(**{_PIPE_URL: [{'items': [_MASTER_PIPE]}, {'items': [_TAG_PIPE]}]})
    monkeypatch.setattr(api, 'circleci_api_get', got)

    found = api.circleci_api_pipeline(_SLUG, branch='v3.1.72')

    assert found['id'] == 'pipe-687'
    assert got.branches() == ['v3.1.72', '']


def test_pipeline_by_branch_checked_on_place(monkeypatch):
    """Фильтр соврал и притащил чужую ветку первой — берётся та, что названа."""
    got = _Get(**{_PIPE_URL: [{'items': [_TAG_PIPE, _MASTER_PIPE]}]})
    monkeypatch.setattr(api, 'circleci_api_get', got)

    found = api.circleci_api_pipeline(_SLUG, branch='master')

    assert found['id'] == 'pipe-686'
    assert got.branches() == ['master']  # второй заход не нужен: совпадение нашлось в первом


def test_pipeline_by_number_walks_pages(monkeypatch):
    """По номеру — обход страниц по `next_page_token`, пока номер не найдётся."""
    got = _Get(**{_PIPE_URL: [{'items': [_MASTER_PIPE], 'next_page_token': 'p2'},
                              {'items': [_TAG_PIPE]}]})
    monkeypatch.setattr(api, 'circleci_api_get', got)

    found = api.circleci_api_pipeline(_SLUG, number=687)

    assert found['id'] == 'pipe-687'
    assert [c.get('page-token') for c in got.calls] == ['', 'p2']


def test_pipeline_number_as_string_from_cli(monkeypatch):
    """Номер строкой (из CLI) — тот же поиск, а не промах по типу."""
    monkeypatch.setattr(api, 'circleci_api_get', _Get(**{_PIPE_URL: [{'items': [_TAG_PIPE]}]}))

    assert api.circleci_api_pipeline(_SLUG, number='687')['id'] == 'pipe-687'


def test_pipeline_unknown_returns_empty_without_raising(monkeypatch):
    monkeypatch.setattr(api, 'circleci_api_get',
                        _Get(**{_PIPE_URL: [{'items': [_MASTER_PIPE]}]}))

    assert api.circleci_api_pipeline(_SLUG, branch='v9.9.9') == {}
    assert api.circleci_api_pipeline(_SLUG, number=12345) == {}


def test_latest_jobs_walks_chain_of_tag_pipeline(monkeypatch):
    """Цепочка за теговым пайплайном: workflow → джобы — тем же поиском, что и карточка."""
    got = _Get(**{
        _PIPE_URL: [{'items': [_MASTER_PIPE]}, {'items': [_TAG_PIPE]}],
        'pipeline/pipe-687/workflow': [{'items': [{'id': 'wf-1', 'name': 'build-n-deploy',
                                                  'status': 'success'}]}],
        'workflow/wf-1/job': [{'items': [{'id': 'job-1', 'name': 'deploy-prod',
                                          'status': 'success', 'job_number': 4}]}],
    })
    monkeypatch.setattr(api, 'circleci_api_get', got)

    out = api.circleci_api_latest_jobs(_SLUG, branch='v3.1.72')

    assert out['number'] == 687 and out['revision'] == 'a' * 40
    assert out['workflows']['build-n-deploy']['jobs']['deploy-prod']['job_number'] == 4


def test_latest_jobs_empty_branch_returns_empty(monkeypatch):
    monkeypatch.setattr(api, 'circleci_api_get', _Get(**{_PIPE_URL: []}))

    assert api.circleci_api_latest_jobs(_SLUG, branch='nov') == {}


def test_latest_jobs_marks_workflow_404_with_pipeline_card(monkeypatch):
    """404 на workflow приходит с карточкой пайплайна на исключении — наличие
    карточки говорит ждущим: пайплайн есть, workflow ещё не читаются (lag)."""
    def fake_get(path, params=None, **over):
        if path.endswith('/workflow'):
            raise api.CircleCiNotFound(404, f'https://circleci.com/api/v2/{path}',
                                       '{"message":"Pipeline run not found"}')
        return {'items': [_MASTER_PIPE]}

    monkeypatch.setattr(api, 'circleci_api_get', fake_get)

    with pytest.raises(api.CircleCiNotFound) as bad:
        api.circleci_api_latest_jobs(_SLUG, branch='master')

    assert bad.value.pipeline['id'] == 'pipe-686'


def test_latest_jobs_marks_jobs_404_with_pipeline_card(monkeypatch):
    """404 с `workflow/<uuid>/job` — та же история: исключение тоже с карточкой,
    иначе ждущий примет lag за отказ по чужому эндпоинту и выбросит трейсбэк."""
    def fake_get(path, params=None, **over):
        if path.endswith('/job'):
            raise api.CircleCiNotFound(404, f'https://circleci.com/api/v2/{path}',
                                       '{"message":"Pipeline run not found"}')
        if path.endswith('/workflow'):
            return {'items': [{'id': 'wf-1', 'name': 'build', 'status': 'running'}]}
        return {'items': [_MASTER_PIPE]}

    monkeypatch.setattr(api, 'circleci_api_get', fake_get)

    with pytest.raises(api.CircleCiNotFound) as bad:
        api.circleci_api_latest_jobs(_SLUG, branch='master')

    assert bad.value.pipeline['id'] == 'pipe-686'


def test_get_404_raises_not_found_which_stays_runtime_error(monkeypatch):
    """404 различим кодом и url (гонка workflow), но для старых `except RuntimeError` — тот же RuntimeError."""
    def fake_open(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {},
                                     io.BytesIO(b'{"message":"Pipeline run not found"}'))

    monkeypatch.setattr(api.urllib.request, 'urlopen', fake_open)
    monkeypatch.setattr(api, 'circleci_api_token', lambda: 'tok')

    with pytest.raises(api.CircleCiNotFound) as bad:
        api.circleci_api_get('pipeline/p-1/workflow')

    assert isinstance(bad.value, RuntimeError)
    assert bad.value.code == 404 and bad.value.url.endswith('/pipeline/p-1/workflow')
    assert 'Pipeline run not found' in str(bad.value)


def test_get_500_raises_plain_circleci_error(monkeypatch):
    def fake_open(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 500, 'Server Error', {},
                                     io.BytesIO(b'boom'))

    monkeypatch.setattr(api.urllib.request, 'urlopen', fake_open)
    monkeypatch.setattr(api, 'circleci_api_token', lambda: 'tok')

    with pytest.raises(api.CircleCiError) as bad:
        api.circleci_api_get('pipelines')
    assert not isinstance(bad.value, api.CircleCiNotFound)


def test_cli_underscore_variant_of_command_is_accepted(monkeypatch, capsys):
    """`job_log` вместо `job-log` — принимается как вариант с `_`≡`-`, джоба та же."""
    monkeypatch.setattr(api, 'circleci_api_slug', lambda path=None: 'gh/o/r')
    seen = {}

    def _log(slug, job, step='', all_steps=False):
        seen.update(slug=slug, job=job)
        return 'step output'

    monkeypatch.setattr(api, 'circleci_api_job_log', _log)

    api._cli(['job_log', '--job', '3'])

    assert seen == {'slug': 'gh/o/r', 'job': 3}
    out_err = capsys.readouterr()
    assert 'step output' in out_err.out and 'job_log → job-log' in out_err.err


def test_cli_wrong_command_says_did_you_mean(capsys):
    """`job_logs` — обычный отказ (код 2) плюс `did you mean: job-log`."""
    with pytest.raises(SystemExit) as gone:
        api._cli(['job_logs'])

    assert gone.value.code == 2
    err = capsys.readouterr().err
    assert 'invalid choice' in err and 'did you mean: job-log' in err
