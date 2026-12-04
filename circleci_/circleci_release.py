"""
Релиз тегом до hold: следующий тег, аннотированная метка на master, ожидание пайплайна.

Продакшен выкладывается push'ем тега (`v3.1.72`): CircleCI поднимает теговый
пайплайн, доходит до `hold-prod` и **ждёт ручного одобрения**. Ручная часть
повторялась каждый раз одинаково и весь прошлый релиз: сочинить следующий тег
по `git tag`, поставить аннотированную метку на master, push, а потом
вслепую опрашивать API — «пайплайн-то теговый, фильтром по ветке не
находится». Здесь это один вызов; одобрение остаётся ручным (кнопка у хозяина).

## Что здесь

* `circleci_release_next_tag(root)` — следующий `vMAJOR.MINOR.PATCH` по тегам origin;
* `circleci_release_tag(root, tag)` — аннотированная метка на `origin/master` + push;
* `circleci_release_wait(slug, tag)` — опрос тегового пайплайна до `hold`
  (встал на одобрение), `success` или `failed`;
* `circleci_release_timeline(slug, pipeline_number)` — трасса джоб пайплайна:
  по строке на джобу, по времени старта, UTC.

Трасса родилась из сверки релиза с продом: `RESULT=SUCCESS` отвечает «пайплайн
закончился», а спрашивают другое — **в какую минуту отработал `deploy-prod`**, чтобы
рядом положить логи и срезы базы. Раньше на это уходил ad-hoc скрипт поверх
`circleci_api_pipelines`/`workflows`/`jobs`; теперь те же вызовы собраны в одну
строку на джобу, а `deployed_at` и `hold_approved_at` доезжают сами.

⚠ Тег ставится на **`origin/master`**, а не на локальную голову: локаль может
отставать, а релизовать надо именно то, что в базе. Перед меткой — `git fetch
origin --tags`: после merge через gh локального объекта коммита может не быть,
и `git tag -a <tag> <sha>` падает с `fatal: bad object type`.
⚠ Workflow в `on_hold` — это не зависший и не упавший: `circleci_watch` такое
не различает и висит до таймаута. Здесь `on_hold` — отдельный исход `hold`.
⚠ `deployed_at` — стоп джобы `deploy*` в CI, а не момент, когда прод ожил: у
приложения после стопа есть свой старт, за ним — `deploy_wait`/`deploy_proof`.
⚠ `seconds` у джобы-одобрения (`hold-prod`) считается от её старта до стопа,
то есть это время, сколько ждали человека, а не время работы.

CLI:

    # какой тег будет следующим
    python3 -m circleci_.circleci_release next --repo /var/www/cashier-service-accounts
    # тег + push + ждать, пока встанет на hold (или упадёт/сядет)
    python3 -m circleci_.circleci_release ship --repo /var/www/cashier-service-accounts
    # просто ждать уже запушенного тега
    python3 -m circleci_.circleci_release wait --repo /var/www/cashier-service-accounts --tag v3.1.72
    # трасса джоб уже ушедшего релиза — когда что реально шло
    python3 -m circleci_.circleci_release timeline --repo /var/www/cashier-service-accounts --tag v3.1.72
    python3 -m circleci_.circleci_release timeline --repo /var/www/cashier-service-accounts --pipeline 687

Исод словами в конец: `RESULT=SUCCESS` | `RESULT=HOLD_WAITING_APPROVAL` |
`RESULT=FAILED pipeline=...` | `RESULT=TIMEOUT` (коды выхода 0/5/4/3).
Ключи в строке только добавляются, старые не двигаются: к `RESULT=... tag=...
pipeline=...` доезжают `deployed_at=` (стоп успешной `deploy*`) и
`hold_approved_at=` (стоп успешной `hold*`, то есть миг нажатой кнопки) —
разбор по `RESULT=` и `pipeline=` работает как раньше.
"""
import argparse
import re
import subprocess
import time
from datetime import datetime, timezone

from circleci_.circleci_api import (circleci_api_job, circleci_api_jobs,
                                    circleci_api_latest_jobs, circleci_api_pipeline,
                                    circleci_api_slug, circleci_api_workflows)
from tool_.tool_cli import ToolArgumentParser

# semver-теги вида v1.2.3 (суффиксов релизных тегов у проекта нет)
_TAG_RX = re.compile(r'^refs/tags/(v?)(\d+)\.(\d+)\.(\d+)\^?$')

_FAILED = ('failed', 'errored', 'timed_out')
_WAIT = 30

# Имена джоб, по которым читают итог выкладки: `deploy-prod` выкладывает,
# `hold-prod` держит пайплайн до кнопки человека.
_DEPLOY_PREFIX = 'deploy'
_HOLD_PREFIX = 'hold'

# Статусы джобы, которая ещё не начиналась: времён нет ни в списке, ни в её
# карточке, — за ними не идём, лишний вызов на каждую ожидающую джобу.
_UNRUN = ('', 'not_run', 'blocked', 'queued', 'pending', 'scheduled', 'action_pending',
          'on_hold', 'unauthorized')

# Чем рисуется неизвестное время в строке трассы.
_NONE = '-'


def circleci_release_next_tag(repo_dir: str = '.', prefix: str = '') -> str:
    """Следующий тег по тегам origin: max semver + 1 к patch.

    Args:
        repo_dir: каталог репозитория.
        prefix: обязательный префикс (`v`); теги без него не участвуют.

    Returns:
        строка вида `v3.1.73`.
    """
    best = (0, 0, 0, '', 'v')
    for ref in _ls_remote(repo_dir):
        m = _TAG_RX.match(ref)
        if m and (prefix == '' or m.group(1) == prefix):
            got = (int(m.group(2)), int(m.group(3)), int(m.group(4)), ref, m.group(1))
            if got[:3] > best[:3]:
                best = got
    if best[:3] == (0, 0, 0):
        raise RuntimeError('на origin нет ни одного semver-тега — префикс неверный?')
    major, minor, patch, _, mark = best
    return f'{mark}{major}.{minor}.{patch + 1}'


def circleci_release_tag(repo_dir: str = '.', tag: str = '', message: str = '',
                        ref: str = 'refs/heads/master') -> dict:
    """Поставить аннотированный тег на голову ветки (по умолчанию origin/master) и push.

    Args:
        repo_dir: каталог репозитория.
        tag: имя; пусто — `circleci_release_next_tag`.
        message: комментарий тега; пусто — имя.
        ref: реф-источник (`refs/heads/master` и т.п.).

    Returns:
        {'tag', 'sha'}.

    Raises:
        RuntimeError: тег уже есть на origin, sha рефа неизвестен (даже после
            fetch) или push не прошёл.
    """
    # ls-remote показывает ref'ы origin, а `git tag -a <tag> <sha>` работает по
    # ЛОКАЛЬным объектам: после merge через gh clone мог их не видеть —
    # `fatal: bad object type`. Сначала fetch, потом разбор sha.
    _run(['git', '-C', repo_dir, 'fetch', 'origin', '--tags', '--quiet'])
    refs = _ls_remote(repo_dir)
    tag = tag or circleci_release_next_tag(repo_dir)
    if f'refs/tags/{tag}' in refs:
        raise RuntimeError(f'тег {tag} уже на origin — следующий через '
                           f'circleci_release_next_tag или задать явно')
    parts = ref.split('/')
    sha = refs.get(ref) or refs.get(f'refs/heads/{ref}') or \
        next((s for r, s in refs.items() if r.endswith('/' + parts[-1])), '')
    if not sha:
        raise RuntimeError(f'sha рефа {ref} неизвестна даже после '
                           f'`git fetch origin --tags` — тег ставить не на что')
    _run(['git', '-C', repo_dir, 'tag', '-a', tag, sha, '-m', message or tag])
    _run(['git', '-C', repo_dir, 'push', 'origin', tag])
    return {'tag': tag, 'sha': sha}


def circleci_release_wait(slug: str, tag: str, timeout: int = 1800,
                          interval: int = _WAIT, until: str = 'hold') -> dict:
    """Ждать теговый пайплайн тега.

    Args:
        slug: `gh/org/repo`.
        tag: имя тега — он же «ветка» пайплайна для API.
        timeout: потолок ожидания, сек.
        interval: пауза между опросами, сек.
        until: `hold` — остановиться на одобрении; `done` — идти до конца
               (hold при этом пережидается).

    Returns:
        {'state': 'hold'|'success'|'failed'|'timeout', 'number', 'workflows'}
        плюс `timeline` — трасса джоб (`circleci_release_timeline`) и, когда
        событие случилось, `deployed_at` с `hold_approved_at`.
    """
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = circleci_api_latest_jobs(slug, branch=tag)
        if last:
            statuses = [w['status'] for w in last['workflows'].values()]
            # `last` первым, `state` после: у latest_jobs свой 'state' пайплайна
            # ('created'/'executing'), он не должен затирать вычисленный исход
            if any(s in _FAILED for s in statuses) or last['state'] in _FAILED:
                return _finish(slug, last, 'failed')
            if all(s == 'success' for s in statuses):
                return _finish(slug, last, 'success')
            if 'on_hold' in statuses and until == 'hold':
                return _finish(slug, last, 'hold')
        time.sleep(interval)
    return _finish(slug, last, 'timeout')


def circleci_release_timeline(slug: str, pipeline_number) -> list:
    """Трасса джоб пайплайна: кто когда шёл — по времени старта, в UTC.

    Args:
        slug: `gh/org/repo`.
        pipeline_number: номер пайплайна (не uuid).

    Returns:
        list[{'name', 'workflow', 'job_number', 'status', 'started_at',
        'stopped_at', 'seconds'}] по одному на джобу всех workflow пайплайна;
        времена — ISO-строками в UTC (`''`, если джоба ещё не начиналась:
        `queued`, зажавшийся `hold-prod`), `seconds` при этом `None`.

    Raises:
        RuntimeError: пайплайна с таким номером не видно.

    ⚠ Времена в списке джоб workflow беднее, чем в карточке джобы: у
    отработавшей джобы там бывает только `started_at`, поэтому недочитанное
    дочитываем `circleci_api_job` — по одной добавочной карте на джобу, у
    которой был статус и не нашлось времени. Дочитка однократна за проход:
    в `circleci_release_wait` трасса строится один раз, когда пайплайн
    досмотрен, а не в каждом опросе.
    ⚠ Держащуюся на approvals джобу (`on_hold`) карточкой не тревожим — времён
    там нет, а `hold_approved_at` появляется только когда кнопка нажата и
    джоба остановилась.
    """
    card = circleci_api_pipeline(slug, number=pipeline_number)
    if not card:
        raise RuntimeError(f'пайплайна #{pipeline_number} у {slug} не видно — '
                           f'номер свежий?')
    rows = []
    for w in circleci_api_workflows(card['id']):
        for j in circleci_api_jobs(w['id']):
            rows.append(_row(w, j))
    rows.sort(key=_order)
    return rows


def circleci_release_timeline_line(row: dict) -> str:
    """Строка трассы одной джобы: `name status started_at..stopped_at (duration)`."""
    return (f"{row['name']} {row['status']} "
            f"{row['started_at'] or _NONE}..{row['stopped_at'] or _NONE} "
            f"({_dur_text(row['seconds'])})")


def circleci_release_deploy_times(rows: list) -> dict:
    """Времена выкладки из трассы — то, с чем сверяют логи и базу прода.

    Args:
        rows: строки `circleci_release_timeline`.

    Returns:
        `{'deployed_at': ...}` — стоп самой поздней успешной джобы `deploy*`;
        `{'hold_approved_at': ...}` — стоп успешной `hold*`, то есть миг, когда
        пайплайн одобрил человек. Ключа нет, если события не было.
    """
    out = {}
    for key, mark in (('deployed_at', _DEPLOY_PREFIX), ('hold_approved_at', _HOLD_PREFIX)):
        done = [r['stopped_at'] for r in rows
                if r['name'].startswith(mark) and r['status'] == 'success' and r['stopped_at']]
        if done:
            out[key] = max(done)
    return out


def _finish(slug: str, last: dict, state: str) -> dict:
    """Исход ожидания плюс трасса джоб; трасса не должна ронять ожидание."""
    got = {**last, 'state': state}
    if not last.get('number'):
        return got
    try:
        rows = circleci_release_timeline(slug, last['number'])
    except RuntimeError as err:
        # API трассы не отдал — исход от этого не меняется, но молчать нельзя
        return {**got, 'timeline_error': str(err)}
    return {**got, 'timeline': rows, **circleci_release_deploy_times(rows)}


def _row(workflow: dict, job: dict) -> dict:
    """Строка трассы из карточки workflow + джобы списка джоб."""
    start, stop, seconds = _times(job)
    status = job.get('status') or ''
    if job.get('id') and status not in _UNRUN and (not start or not stop):
        try:
            later = _times({**job, **circleci_api_job(job['id'])})
        except RuntimeError:
            later = (None, None, None)  # карточка недоступна — строка без времён
        start = start or later[0]
        stop = stop or later[1]
        seconds = seconds if seconds is not None else later[2]
    if start and stop and seconds is None:
        seconds = int((stop - start).total_seconds())
    return {'name': job.get('name') or '', 'workflow': workflow.get('name') or '',
            'job_number': job.get('job_number') or 0, 'status': status,
            'started_at': _text(start), 'stopped_at': _text(stop), 'seconds': seconds}


def _times(job: dict) -> tuple:
    """Времена джобы из любого ответа API: старт, стоп, длительность в секундах.

    Стоп в разных эндпоинтах зовётся то `stopped_at`, то `finished_at`, а
    длительность — `duration`; берём что есть, отсутствующее остаётся `None`.
    """
    start = _ts(job.get('started_at'))
    stop = _ts(job.get('stopped_at') or job.get('finished_at'))
    seconds = _secs(job.get('duration'))
    if seconds is None and start and stop:
        seconds = int((stop - start).total_seconds())
    return start, stop, seconds


def _secs(value) -> int | None:
    """Длительность из ответа API секундами: число — оно и есть, прочее — None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _ts(value) -> datetime | None:
    """ISO-время API (`2026-11-18T09:31:02.417Z`) как naive UTC; мусор — None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        got = datetime.fromisoformat(text)
    except ValueError:
        return None
    if got.tzinfo is not None:
        got = got.astimezone(timezone.utc).replace(tzinfo=None)
    return got


def _text(when: datetime | None) -> str:
    """Naive UTC-datetime тем же форматом, что в ответах API; пусто — пустая строка."""
    return when.strftime('%Y-%m-%dT%H:%M:%SZ') if when else ''


def _dur_text(seconds) -> str:
    """Длительности читаемый вид: `45s`, `1m09s`, `2h03m`; нет её — `-`."""
    if seconds is None:
        return _NONE
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m{seconds % 60:02d}s'
    return f'{seconds // 3600}h{seconds % 3600 // 60:02d}m'


def _order(row: dict) -> tuple:
    """Порядок трассы: по времени старта; безвременные (queued, зажавшийся hold) — в конец.

    ISO-строки одного формата сравниваются как времена, возиться с datetime тут
    нечего. Без ключа старта порядок по номеру джобы, а у безвременных — по
    имени: он не зависит от того, в каком порядке их ответил API.
    """
    return (not row['started_at'], row['started_at'], row['job_number'], row['name'])


def _ls_remote(repo_dir: str) -> dict:
    """ref -> sha с origin одной командой (`ls-remote --refs`)."""
    out = _run(['git', '-C', repo_dir, 'ls-remote', '--refs', 'origin'])
    refs = {}
    for line in out.splitlines():
        sha, _, ref = line.partition('\t')
        refs[ref.strip()] = sha.strip()
    return refs


def _run(argv: list) -> str:
    got = subprocess.run(argv, capture_output=True, text=True)
    if got.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} -> {got.stderr.strip()[:200]}")
    return got.stdout


def _cli(argv=None):
    """CLI: `python -m circleci_.circleci_release next|ship|wait|timeline --repo PATH …`."""
    ap = ToolArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('cmd', choices=('next', 'ship', 'wait', 'timeline'))
    ap.add_argument('--repo', default='.', help='каталог репозитория')
    ap.add_argument('--tag', default='', help='имя тега; пусто — следующий')
    ap.add_argument('--pipeline', type=int, default=0, help='номер пайплайна для timeline')
    ap.add_argument('--until', choices=('hold', 'done'), default='hold')
    ap.add_argument('--timeout', type=int, default=1800)
    a = ap.parse_args(argv)
    if a.cmd == 'next':
        print(circleci_release_next_tag(a.repo))
        return
    slug = circleci_api_slug(a.repo)
    if a.cmd == 'timeline':
        if not (a.pipeline or a.tag):
            raise SystemExit('timeline требует --tag или --pipeline')
        number = a.pipeline or (circleci_api_pipeline(slug, branch=a.tag) or {}).get('number')
        if not number:
            raise SystemExit(f'пайплайна для {a.pipeline or a.tag} у {slug} не видно')
        rows = circleci_release_timeline(slug, number)
        print(f'пайплайн #{number} {slug}')
        for job in rows:
            print('  ' + circleci_release_timeline_line(job))
        extra = ' '.join(f'{k}={v}' for k, v in circleci_release_deploy_times(rows).items())
        print(f'  {extra}' if extra else '  успешной выкладки `deploy*` не было')
        return
    tag = a.tag
    if a.cmd == 'ship':
        tag = circleci_release_tag(a.repo, tag).get('tag') or tag
        print(f'тег {tag} запушен, жду пайплайн {slug}…')
    elif not tag:
        raise SystemExit('wait требует --tag')
    got = circleci_release_wait(slug, tag, a.timeout, until=a.until)
    for name, wf in (got.get('workflows') or {}).items():
        print(f'  workflow {name}: {wf["status"]}')
    if got.get('timeline_error'):
        print(f'  трасса джоб недоступна: {got["timeline_error"]}')
    elif got.get('timeline'):
        print('  трасса джоб (UTC):')
        for job in got['timeline']:
            print('    ' + circleci_release_timeline_line(job))
    end = {'success': 'SUCCESS', 'hold': 'HOLD_WAITING_APPROVAL',
           'failed': f"FAILED pipeline={got.get('number')}",
           'timeout': 'TIMEOUT'}[got['state']]
    code = {'success': 0, 'hold': 5, 'failed': 4, 'timeout': 3}[got['state']]
    # ключи только добавляются в конец строки: разбор по `RESULT=`/`pipeline=`
    # не должен почуять разницы со старым форматом
    line = f'RESULT={end} tag={tag} pipeline={got.get("number", "?")}'
    for key in ('deployed_at', 'hold_approved_at'):
        if got.get(key):
            line += f' {key}={got[key]}'
    print(line)
    raise SystemExit(code)


if __name__ == '__main__':
    _cli()
