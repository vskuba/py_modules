"""
Доска статусов CircleCI: одна таблица последних пайплайнов по связке целей repo×branch.

`circleci_watch` стережёт одну ветку за раз, а на проверке выкладки смотреть надо
сразу несколько веток нескольких сервисов. Гонять `--probe` по каждой ветке
руками — собирать ответ глазами; здесь всё одной командой: доска показывает
состояние разом, а `--wait` сидит до финала всех целей и печатает строку на
каждую перемену — фоновый прогон виден progress'ом, а не молчанием.

## Что здесь

* `circleci_board_targets(args, repos, branches)` — цели из `slug:branch` и из
  прямого произведения `--repos` × `--branches` (с префиксом `gh/BlackrockM/`).
* `circleci_board_snapshot(targets)` — один снимок: на цель строка с номером
  пайплайна, sha, статусами workflow и вердиктом; пайплайн, чьих workflow API
  ещё не отдаёт, — вердикт `pending (CircleCI API lag)`, а не «нет пайплайнов».
* `circleci_board_state(workflows)` — вердикт по статусам workflow: `success` /
  `failed` / `hold` / `running` / `empty`.
* `circleci_board_gh_jobs(slug, revision)` — запасной источник, когда workflow
  нечитаемы: GitHub-статусы коммита (`ci/circleci: <джоба>`), которые CircleCI
  докладывает исправно и в те часы, когда его собственный API молчит.
* `circleci_board_wait(targets, ...)` — опрос до финала каждой цели, `(rows, timed_out)`.
* `circleci_board_exit(rows)` — код выхода: 0 — всё success, 4 — есть провал,
  5 — ждёт approvals, 3 — ещё идёт или таймаут.

⚠ `on_hold` на доске показывается как `hold` и, в отличие от `circleci_watch`,
считается финалом: ожидание ручного approvals — это итог, а не зависание
(так же трактует его `circleci_release`).
⚠ workflow у свежего пайплайна поднимаются на секунды позже него, а в дни
инцидентов CircleCI API отдаёт данные пайплайнов на десятки минут — иногда
часы — позже, чем создаёт их (status.circleci.com, «Issues with loading
pipeline data»). 404 «Pipeline run not found» на workflow пайплайна — lag в
любом возрасте пайплайна: в `--wait` цель с ним pending, цикл опрашивает её
до самого `timeout` и ни при каком раскладе не печатает трейсбэк; без `--wait`
строка так же называет пайплайн номером и sha с lag-вердиктом. Пока workflow
нечитаемы, статусы джоб доска берёт из GitHub-статусов ревижена
(`circleci_board_gh_jobs`) — они выживают и в такие часы; не читается и там —
вердикт остаётся `pending (CircleCI API lag)`. Строка «нет пайплайнов» —
только про ветку без пайплайнов вовсе. 404 без карточки пайплайна (чужой
эндпоинт) — отказ сразу.
⚠ workflow `setup` порождает `build-n-deploy` в том же пайплайне и появляется
в списке workflow раньше порождённого: `setup=success` сам по себе ничего не
значит — цель финальна, когда финальны **все** workflow пайплайна.

CLI:

    python -m circleci_.circleci_board gh/BlackrockM/cashier-service-apm:dev \\
        gh/BlackrockM/cashier-service-apm:staging [--wait] [--timeout 1500] [--interval 30] [--json]
    python -m circleci_.circleci_board --repos cashier-service-apm,cashier-service-accounts \\
        --branches dev,staging --wait
"""
import argparse
import json
import sys
import time

from circleci_.circleci_api import CircleCiNotFound, circleci_api_latest_jobs
from commit_.commit_status import commit_status_checks
from tool_.tool_cli import ToolArgumentParser

# Префикс slug'ов для `--repos`: репы называют коротким именем.
CIRCLECI_BOARD_PREFIX = 'gh/BlackrockM/'

# С vcs-типа начинается slug CircleCI: `gh/<org>/<repo>` в облаке, `-enterprise`
# на серверах. Короткое имя репа без префикса — только через `--repos`.
CIRCLECI_BOARD_VCS = ('gh/', 'bb/', 'gh-enterprise/', 'bb-enterprise/')

# Реже — узнаёшь об отказе с опозданием в лишний шаг; чаще — стучишь впустую
# (те же соображения, что у CIRCLECI_WATCH_EVERY).
CIRCLECI_BOARD_INTERVAL = 30

# Пайплайны с деплоем идут десятками минут; больше — повод смотреть глазами.
CIRCLECI_BOARD_TIMEOUT = 1500

# Финальные статусы workflow в выводе доски (`on_hold` → `hold`). `not_run` —
# пропущен и не поедёт (как в circleci_watch); `hold` здесь финал, в отличие
# от watch: approval ждёт человек, не таймер.
CIRCLECI_BOARD_FINAL = ('success', 'failed', 'errored', 'error', 'canceled', 'not_run', 'hold')

# Финальные, но не success — по ним вердикт `failed`.
CIRCLECI_BOARD_BAD = ('failed', 'errored', 'error', 'canceled', 'not_run')

# Вердикт цели, чей пайплайн виден, а workflow API ещё не отдаёт: 404
# «Pipeline run not found» (гонка поднятия или отставание в дни инцидентов) или
# пустой список workflow. Строка при этом называет пайплайн, вердикт не финален.
CIRCLECI_BOARD_LAG = 'pending (CircleCI API lag)'

# 404 «Pipeline run not found» с карточкой пайплайна на исключении — lag: в дни
# инцидентов CircleCI (status.circleci.com, «Issues with loading pipeline
# data») данные пайплайнов приходят на десятки минут — иногда часы — позже
# самих пайплайнов. `--wait` пережидает такое до `timeout` сам, отметившись
# этой заметкой один раз.
CIRCLECI_BOARD_LAG_NOTE = ('CircleCI API lags (pipeline data not readable yet) '
                           '- see status.circleci.com')

# Под таким context CircleCI докладывает каждую джобу в GitHub-статусы коммита
# — они работают и тогда, когда API CircleCI данные пайплайнов не отдаёт.
CIRCLECI_BOARD_GH_CONTEXT = 'ci/circleci: '

# GitHub-состояние статуса → статус джобы на доске; `pending` у GitHub — это и
# очередь CircleCI, и уже идущая джоба: на доске то же `running`.
CIRCLECI_BOARD_GH_STATE = {'success': 'success', 'failure': 'failed',
                           'error': 'errored', 'pending': 'running'}


def circleci_board_targets(args=(), repos: str = '', branches: str = '') -> list:
    """Цели `(slug, branch)`: из аргументов `slug:branch` и из произведения реп×веток.

    Args:
        args: позиции CLI вида `gh/org/repo:dev`, по порядку.
        repos: репы через запятую; без слэша — с префиксом `gh/BlackrockM/`.
        branches: ветки через запятую; каждая × каждый реп.

    Raises:
        SystemExit: цель без `:branch`, slug без vcs-префикса (код 2) или
            `--repos` без `--branches`.
    """
    out = []
    for text in args:
        slug, sep, branch = text.rpartition(':')
        if not sep or not slug or not branch:
            raise SystemExit(f'цель `{text}`: нужно `slug:branch`, напр. gh/org/repo:dev')
        if not slug.startswith(CIRCLECI_BOARD_VCS):
            print(f'slug `{slug}`: CircleCI ждёт vcs-префикс, формат `gh/<org>/<repo>` '
                  f'(org — из git-remote репы; короткое имя репа без префикса — '
                  f'через --repos с --branches)', file=sys.stderr)
            raise SystemExit(2)
        out.append((slug, branch))
    if repos:
        repys = [x.strip() for x in repos.split(',') if x.strip()]
        brs = [x.strip() for x in branches.split(',') if x.strip()]
        if not brs:
            raise SystemExit('к --repos нужны --branches')
        for repo in repys:
            slug = CIRCLECI_BOARD_PREFIX + repo if '/' not in repo else 'gh/' + repo
            out += [(slug, br) for br in brs]
    return out


def circleci_board_state(workflows: dict) -> str:
    """Вердикт по статусам workflow цели: `success` / `failed` / `hold` / `running` / `empty`."""
    statuses = list(workflows.values())
    if not statuses:
        return 'empty'
    if not all(s in CIRCLECI_BOARD_FINAL for s in statuses):
        # и провал при незавершённых соседях — ещё не вердикт: мерило одно на всех
        return 'running'
    if any(s in CIRCLECI_BOARD_BAD for s in statuses):
        return 'failed'
    return 'hold' if any(s == 'hold' for s in statuses) else 'success'


def circleci_board_line(row: dict, width: int = 0) -> str:
    """Одна цель на доске: slug, ветка, номер пайплайна, sha, статусы workflow, вердикт.

    «нет пайплайнов» — про цель, где пайплайна нет вовсе (`number: None`);
    пайплайн с ещё нечитаемыми workflow остаётся назван номером и sha.
    """
    head = f"{row['slug']} {row['branch']}".ljust(width)
    if row['number'] is None:
        return f'{head} — нет пайплайнов'
    wf = ' '.join(f'{name}={status}' for name, status in row['workflows'].items())
    return f"{head} #{row['number']} {row['sha']}{' ' + wf if wf else ''} [{row['state']}]"


def circleci_board_table(rows: list) -> str:
    """Таблица доски: строки целей, шапки выровнены в колонку."""
    width = max((len(f"{r['slug']} {r['branch']}") for r in rows), default=0)
    return '\n'.join(circleci_board_line(r, width) for r in rows)


def circleci_board_gh_jobs(slug: str, revision: str) -> dict:
    """Запасной источник статусов: GitHub-статусы коммита-ревижена пайплайна.

    CircleCI докладывает каждую джобу в `gh api
    repos/<org>/<repo>/commits/<sha>/status` контекстом `ci/circleci: <джоба>`;
    эти доклады доходят и в часы инцидентов, когда собственный API CircleCI
    («Issues with loading pipeline data») пайплайны не отдаёт.

    Args:
        slug: `gh/org/repo` — для чужого vcs (bitbucket, enterprise) запасного
            источника через gh нет.
        revision: полный sha пайплайна (не 7-символьный).

    Returns:
        `{джоба: статус}` с GitHub-состояниями, переведёнными на язык доски
        (`running` / `success` / `failed` / `errored`); `{}` — взять оттуда
        нечего: gh недоступен, статусов CircleCI на коммите ещё нет.
    """
    if not slug.startswith('gh/') or not revision:
        return {}
    try:
        got = commit_status_checks(revision, repo=slug[len('gh/'):])
    except RuntimeError:  # gh не установлен / не авторизован / отказ api.github.com
        return {}
    return {ctx[len(CIRCLECI_BOARD_GH_CONTEXT):]:
            CIRCLECI_BOARD_GH_STATE.get(chk['state'], 'running')
            for ctx, chk in got['checks'].items()
            if ctx.startswith(CIRCLECI_BOARD_GH_CONTEXT)}


def _lag_view(slug: str, branch: str, revision: str, lag: set | None) -> tuple:
    """Статусы и вердикт цели с нечитаемыми workflow: сначала GitHub-статусы
    ревижена, нет их — lag-вердикт. Цель запоминается в `lag` в любом случае."""
    if lag is not None:
        lag.add((slug, branch))
    gh = circleci_board_gh_jobs(slug, revision)
    return gh, (circleci_board_state(gh) if gh else CIRCLECI_BOARD_LAG)


def circleci_board_snapshot(targets: list, lag: set | None = None) -> list:
    """Один снимок всех целей, без ожидания: по строке на цель.

    Args:
        targets: цели из `circleci_board_targets`.
        lag: множество целей, чьи workflow API ещё не отдаёт, общий между
            снимками; если задан, отстающие в него записываются — по нему
            `--wait` показывает заметку про отставание API один раз. На сам
            снимок его наличие не влияет.

    404 «Pipeline run not found» (или пустой список workflow) у пайплайна,
    карточка которого читается, — lag в любом возрасте пайплайна: в дни
    инцидентов CircleCI делает пайплайны читаемыми на часы позже, чем создаёт.
    Статусы такой цели берутся из GitHub-статусов ревижена, а не читается и
    там — вердикт `pending (CircleCI API lag)`. 404 без карточки пайплайна
    (чужой эндпоинт) — отказ сразу, лаг он или нет.

    Returns:
        Список `{slug, branch, number, sha, workflows, state}`; в `workflows`
        статусы уже в выводе доски (`hold` вместо `on_hold`), `state` — вердикт
        `circleci_board_state`, `pending (CircleCI API lag)` на пайплайн, чьи
        workflow ещё не читаются, и `empty` только на ветку без пайплайнов.
    """
    rows = []
    for slug, branch in targets:
        try:
            got = circleci_api_latest_jobs(slug, branch)
        except CircleCiNotFound as err:
            card = err.pipeline
            if card is None:
                raise  # не workflow пайплайна: 404 настоящий, не lag
            wf, state = _lag_view(slug, branch,
                                  (card.get('vcs') or {}).get('revision', ''), lag)
            # пайплайн есть — строка обязана его назвать, даже без workflow
            rows.append({'slug': slug, 'branch': branch, 'number': card.get('number'),
                         'sha': (card.get('vcs') or {}).get('revision', '')[:7],
                         'workflows': wf, 'state': state})
            continue
        row = {'slug': slug, 'branch': branch, 'number': None, 'sha': '',
               'workflows': {}, 'state': 'empty'}
        if got:
            row['number'] = got['number']
            row['sha'] = got['revision'][:7]
            row['workflows'] = {name: _shown(w['status']) for name, w in got['workflows'].items()}
            if not row['workflows']:
                # пайплайн есть, список workflow пуст — та же гонка без 404
                row['workflows'], row['state'] = _lag_view(slug, branch,
                                                          got['revision'], lag)
            else:
                row['state'] = circleci_board_state(row['workflows'])
        rows.append(row)
    return rows


def circleci_board_wait(targets: list, timeout: int = CIRCLECI_BOARD_TIMEOUT,
                        interval: int = CIRCLECI_BOARD_INTERVAL, emit=None) -> tuple:
    """Опрашивать цели, пока вердикт каждой не станет финальным; вернуть `(rows, timed_out)`.

    Финалом вердикта считаются `success`, `failed` и `hold`: hold ждёт человека,
    а не таймера; `running`, `empty` (пайплайн ещё не поднялся после push) и
    `pending (CircleCI API lag)` (пайплайн есть, workflow API ещё не отдаёт)
    ждём до `timeout`. 404 «Pipeline run not found» — lag в любом возрасте
    пайплайна: цель остаётся pending и цикл опрашивает её до `timeout`, ни при
    каком раскладе не прерываясь трейсбэком (в дни инцидентов CircleCI делает
    пайплайны читаемыми на часы позже; заметка про отставание API показывается
    один раз), строка цели при этом называет пайплайн номером и sha. Пока
    workflow нечитаемы, статусы джоб — из GitHub-статусов ревижена, и по ним
    цель вполне может дойти до финала, не дождавшись CircleCI API. Прочие 404
    (без карточки пайплайна) — отказ сразу.

    Args:
        targets: цели из `circleci_board_targets`.
        timeout: предел ожидания, сек.
        interval: пауза между опросами, сек.
        emit: `callable(row)` на каждую перемену в picture цели (первый снимок
            тоже считается) — фоновый прогон показывает progress, а не молчит.
    """
    emit = emit or (lambda row: print(circleci_board_line(row)))
    started = time.monotonic()
    seen: dict = {}
    lag: set = set()
    noted: set = set()
    while True:
        rows = circleci_board_snapshot(targets, lag)
        for key in lag - noted:  # про отставание API — один раз, не каждым тиком
            print(f'{key[0]} {key[1]}: {CIRCLECI_BOARD_LAG_NOTE}', file=sys.stderr)
        noted |= lag
        for row in rows:
            key = (row['slug'], row['branch'])
            sig = (row['number'], row['sha'], tuple(row['workflows'].items()))
            if seen.get(key) != sig:
                seen[key] = sig
                emit(row)
        if all(r['state'] in ('success', 'failed', 'hold') for r in rows):
            return rows, False
        if time.monotonic() - started >= timeout:
            return rows, True
        time.sleep(interval)


def circleci_board_exit(rows: list) -> int:
    """Код выхода: 0 — всё success, 4 — есть провал, 5 — кто-то на approvals, 3 — ещё идёт.

    Ранжирование, что у `circleci_watch --probe`: провал перевешивает ожидание;
    за держание на approvals — 5, как `RESULT=HOLD_WAITING_APPROVAL` у
    `circleci_release`.
    """
    states = [r['state'] for r in rows]
    if 'failed' in states:
        return 4
    if any(s not in ('success', 'failed', 'hold') for s in states):
        return 3
    return 5 if 'hold' in states else 0


def _shown(status: str) -> str:
    """Статус workflow в выводе доски: `on_hold` — ручное approval, показываем `hold`."""
    return 'hold' if status == 'on_hold' else status


def _cli(argv=None):
    ap = ToolArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('targets', nargs='*', help='цели `slug:branch`')
    ap.add_argument('--repos', default='', help='репы через запятую, без префикса gh/BlackrockM/')
    ap.add_argument('--branches', default='', help='ветки через запятую — произведение с --repos')
    ap.add_argument('--wait', action='store_true', help='ждать финала всех целей')
    ap.add_argument('--timeout', type=int, default=CIRCLECI_BOARD_TIMEOUT)
    ap.add_argument('--interval', type=int, default=CIRCLECI_BOARD_INTERVAL)
    ap.add_argument('--json', dest='as_json', action='store_true')
    a = ap.parse_args(argv)
    targets = circleci_board_targets(a.targets, a.repos, a.branches)
    if not targets:
        raise SystemExit('целей нет: перечисли `slug:branch` или дай --repos с --branches')
    emit = ((lambda row: print(json.dumps(row, ensure_ascii=False))) if a.as_json
            else (lambda row: print(circleci_board_line(row))))

    if a.wait:
        rows, timed_out = circleci_board_wait(targets, timeout=a.timeout,
                                              interval=a.interval, emit=emit)
        if not a.as_json and not timed_out:
            print()
            print(circleci_board_table(rows))
    else:
        rows = circleci_board_snapshot(targets)
        print(json.dumps(rows, ensure_ascii=False) if a.as_json else circleci_board_table(rows))
    sys.exit(circleci_board_exit(rows))


if __name__ == '__main__':
    _cli()
