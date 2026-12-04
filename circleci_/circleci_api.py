"""
CircleCI API v2: пайплайны, workflow, джобы — без ручного тыка в эндпоинты.

Модуль родился на выладке, где добыть «почему упало» руками стоило часов тыка:
ловушки API не описаны так, чтобы найтись с ходу, а выглядят как сломанный
эндпоинт. Карта ловушек — в docstring, она и есть половина ценности модуля.

## Карта API (проверено на живом проекте, 2026-11)

* **Логи — через карточку v1.1, не через v2.** У v2 нет эндпоинтов вывода
  (`openapi.json` молчит), и это ввёл в заблуждение: казалось, логов нет вовсе.
  Но `/api/v1.1/project/{slug}/{номер}` отвечает на **тот же CCIPAT-токен**
  (заголовок `Circle-Token`), а в карточке у каждого шага есть
  `actions[0].output_url` — presigned-адрес потока консоли (`…/api/private/
  output/presigned/…`), его тело — JSON-массив чанков `{"message": …}`.
  Это и есть полный лог джобы: `circleci_api_job_log`. Раньше верили, что
  путь к логу один — `Rerun Job with SSH` руками человека; теперь это только
  для интерактивной отладки.
* **workflow спрашивает по uuid пайплайна, не по номеру**: `/pipeline/687/...`
  отвечает «Invalid pipeline ID» — и это выглядит как сломанный эндпоинт, а
  это номер вместо uuid.
* **404 `Pipeline run not found` на `pipeline/<uuid>/workflow` (и на `workflow/<uuid>/job`)
  — гонка, не провал**: workflow поднимаются на секунды позже пайплайна, а в дни
  инцидентов на CircleCI (status.circleci.com, «Issues with loading pipeline
  data») API отдаёт данные пайплайнов на десятки минут — иногда и часы — позже,
  чем создаёт их. `circleci_api_latest_jobs` вешает карточку пайплайна на
  исключение (`CircleCiNotFound.pipeline`) — 404 с карточкой значит «пайплайн
  есть, workflow ещё не читаются», 404 без карточки — отказ по существу (см.
  `circleci_board_wait`).
* **GraphQL (`circleci.com/graphql`) — тупик**: отвечает без авторизации,
  интроспекции нет, полей пайплайнов/джоб под токеном не найдено. Не трать время.
* **Токен только на чтение: любой POST даёт `403 Permission denied`.** Проверено
  2026-11-18 на `workflow/{uuid}/rerun` и на запуске пайплайна
  `project/{slug}/pipeline` (так же, как Approval `hold-prod`). Если упал не код,
  а инфраструктура (например, `setup` не скачал пайплайн: `tar: This does not
  look like a tar archive`), перезапуск делает человек кнопкой «Rerun workflow
  from failed» в UI. Писать обёртку rerun под этот токен незачем.
* Цепочка, которая работает: `pipeline?branch=` → (uuid) `pipeline/{uuid}/workflow`
  → (uuid) `workflow/{uuid}/job` → (uuid) `jobs/{uuid}`.

## Что здесь есть

* `circleci_api_token` — токен из окружения или `~/.config/circleci_token`.
* `circleci_api_pipelines` — пайплайны проекта, можно фильтром по ветке.
* `circleci_api_pipeline` — карточка одного пайплайна по ветке/тегу или по номеру.
* `circleci_api_workflows` — workflow пайплайна (по uuid).
* `circleci_api_jobs` — джобы workflow с номерами, статусами и uuid.
* `circleci_api_job` — детали одной джобы (времена; логов нет — см. карту).
* `circleci_api_job_log` — полный лог джобы: карточка v1.1 → output_url шага.
* `circleci_api_latest_jobs` — вся цепочка до джоб последнего пайплайна ветки.

CLI:

    python -m circleci_.circleci_api pipelines --slug gh/org/repo --branch dev
    python -m circleci_.circleci_api pipeline --slug gh/org/repo --branch v3.1.72
    python -m circleci_.circleci_api pipeline --slug gh/org/repo --number 687
    python -m circleci_.circleci_api jobs --slug gh/org/repo --branch dev
    python -m circleci_.circleci_api jobs --workflow <uuid-workflow>
    python -m circleci_.circleci_api job-log --job 3957 --tail 40

⚠ `slug` — это `gh/<org>/<repo>` (или git-remote из текущего каталога, если
каталог — клон того же проекта).
"""
import argparse
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from tool_.tool_cli import ToolArgumentParser

BASE = 'https://circleci.com/api/v2'
BASE_V1 = 'https://circleci.com/api/v1.1/project'


class CircleCiError(RuntimeError):
    """HTTP-отказ CircleCI: код, адрес и кусок тела — потомок RuntimeError, чтобы
    старые `except RuntimeError` не разъехались, а новые читатели различали коды."""

    def __init__(self, code: int, url: str, body: str = ''):
        super().__init__(f'{code} {url}: {body}')
        self.code = code
        self.url = url
        self.body = body


class CircleCiNotFound(CircleCiError):
    """404. Для workflow-данных пайплайна (`pipeline/<uuid>/workflow`,
    `workflow/<uuid>/job`) — это гонка поднятия (в дни инцидентов — на часы),
    а не провал цели. `circleci_api_latest_jobs` навешивает на исключение
    `pipeline` — карточку пайплайна, чьих workflow не дождались; наличие
    карточки и отличает lag-404 («подожди») от отказа по чужому эндпоинту."""

    pipeline: dict | None = None


def circleci_api_token() -> str:
    """Токен CircleCI: окружение `CIRCLE_TOKEN`, иначе `~/.config/circleci_token`.

    Raises:
        RuntimeError: токена нет ни там, ни там.
    """
    tok = os.environ.get('CIRCLE_TOKEN', '').strip()
    if tok:
        return tok
    path = os.path.expanduser('~/.config/circleci_token')
    if os.path.exists(path):
        return open(path).read().strip()
    raise RuntimeError('CircleCI-токена нет: задай CIRCLE_TOKEN или ~/.config/circleci_token')


def circleci_api_slug(repo_dir: str = '.') -> str:
    """Слаг проекта `gh/org/repo` из git-remote текущего каталога.

    Raises:
        RuntimeError: каталог не git или remote без github.com.
    """
    try:
        url = subprocess.run(['git', '-C', repo_dir, 'remote', 'get-url', 'origin'],
                             capture_output=True, text=True, check=True).stdout.strip()
    except subprocess.CalledProcessError:
        raise RuntimeError(f'не git-клон: {repo_dir}')
    for sep in ('github.com:', 'github.com/'):
        if sep in url:
            tail = url.split(sep, 1)[1].removesuffix('.git').strip('/')
            if '/' in tail:
                return 'gh/' + tail
    raise RuntimeError(f'в remote нет github.com: {url}')


def circleci_api_get(path: str, params: dict | None = None,
                     token: str | None = None, timeout: float = 15,
                     base: str = BASE):
    """GET к API (v2 по умолчанию); возвращает разобранный JSON.

    Args:
        path: путь после версии, напр. `project/gh/org/repo/pipeline`.
        params: query-параметры, пустые отбрасываются.
        token: перебивает `circleci_api_token`.
        base: префикс версии; `BASE_V1` для карточек v1.1.

    Raises:
        CircleCiError: HTTP-ошибка — текст ответа в сообщении; на 404 —
            `CircleCiNotFound` (оба — потомки RuntimeError).
    """
    tok = token or circleci_api_token()
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, '')})
    url = f'{base}/{path}' + (f'?{query}' if query else '')
    req = urllib.request.Request(url, headers={'Circle-Token': tok})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as err:
        cls = CircleCiNotFound if err.code == 404 else CircleCiError
        raise cls(err.code, url, err.read().decode(errors='replace')[:200])


def circleci_api_pipelines(slug: str, branch: str = '', page_size: int = 20,
                           page_token: str = '') -> dict:
    """Пайплайны проекта, свежие сверху.

    Args:
        slug: `gh/org/repo`.
        branch: фильтр по ветке; пусто — все.
        page_size: страницей до 100.
        page_token: продолжение страницы из прошлого ответа.

    Returns:
        `{'items': [...], 'next_page_token': ...}`; в items — `id` (uuid),
        `number`, `state`, `vcs.revision`, `vcs.branch`.
    """
    return circleci_api_get(f'project/{slug}/pipeline',
                            {'branch': branch, 'page-size': page_size,
                             'page-token': page_token})


def circleci_api_pipeline(slug: str, branch: str = '', number: int = 0, pages: int = 3) -> dict:
    """Карточка одного пайплайна — по ветке (для тегового — по тегу) или по номеру.

    Args:
        slug: `gh/org/repo`.
        branch: имя ветки; для релизного пайплайна push'а тега — имя тега.
        number: номер пайплайна; если задан, ветка не смотрит.
        pages: сколько страниц по 100 обойти (по номеру — пока не кончились).

    Returns:
        Первый совпавший item: `id` (uuid для `circleci_api_workflows`),
        `number`, `state`, `vcs`; `{}` — пайплайна не видно.

    Raises:
        RuntimeError: отказ API (см. `circleci_api_get`).

    ⚠ Тег фильтром `branch=` не отдаётся: у тегового пайплайна в `vcs` ветка
    пустая, а имя — в `vcs.tag`. Промахнувшись с фильтром, повторяем без него
    и сверяем на месте; фильтр по ветке тоже проверяем на месте — старые
    инстансы отвечали без него.
    """
    if number:
        return _pipeline_scan(slug, '', pages, lambda p: _num(p.get('number')) == _num(number))
    for filt in (branch, ''):
        hit = _pipeline_scan(slug, filt, pages, lambda p: _named(p, branch))
        if hit:
            return hit
    return {}


def circleci_api_workflows(pipeline_id: str) -> list:
    """Workflow пайплайна: `name`, `status`, `id` (uuid для `circleci_api_jobs`).

    Raises:
        RuntimeError: передан номер пайплайна вместо uuid («Invalid pipeline ID»).
    """
    return circleci_api_get(f'pipeline/{pipeline_id}/workflow')['items']


def circleci_api_jobs(workflow_id: str) -> list:
    """Джобы workflow: `name`, `job_number`, `status`, `id` (uuid для `circleci_api_job`)."""
    return circleci_api_get(f'workflow/{workflow_id}/job')['items']


def circleci_api_job(job_id: str) -> dict:
    """Детали джобы по uuid: времена `started_at`/`stopped_at`, статус. Лога тут нет."""
    return circleci_api_get(f'jobs/{job_id}')


def circleci_api_job_log(slug: str, job_number: int, step: str = '',
                         all_steps: bool = False) -> str:
    """Полный консольный лог джобы, очищенный от ANSI-кодов и `\\r`.

    Путь: карточка v1.1 (`project/{slug}/{номер}`) → шаги → `output_url`
    экшенов → JSON-чанки `{"message": ...}`. По умолчанию берётся упавший шаг
    (exit_code != 0) или, если он не опознан, шаги с логом целиком; `step` —
    подстрока имени шага, `all_steps` — собрать всё.

    Raises:
        RuntimeError: карточка или поток шага недоступны.
    """
    card = circleci_api_get(f'{slug}/{job_number}', base=BASE_V1, timeout=30)
    steps = card.get('steps', [])
    chosen = []
    for s_ in steps:
        if step and step not in (s_.get('name') or ''):
            continue
        acts = s_.get('actions') or []
        # без указания шага берём только упавший; пустой exit_code — шаг ещё
        # не отчитался, это не провал
        if all_steps or step or any(a.get('exit_code') for a in acts):
            chosen.append((s_, acts))
    if not chosen and not step:
        chosen = [(s_, s_.get('actions') or []) for s_ in steps]
    parts = []
    for s_, acts in chosen:
        name = s_.get('name') or ''
        for a in acts:
            url = a.get('output_url')
            if not url:
                continue
            req = urllib.request.Request(url, headers={'Circle-Token': circleci_api_token()})
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = resp.read().decode('utf-8', 'replace')
            try:
                chunks = json.loads(body)
                body = ''.join(c.get('message', '') for c in chunks)
            except (json.JSONDecodeError, AttributeError):
                pass
            parts.append(f'===== шаг: {name} =====\n' + _clean(body))
    if not parts:
        raise RuntimeError(f'шаг {step!r} без лога в джобе {job_number}')
    return '\n'.join(parts)


def _clean(text: str) -> str:
    """Консольный поток к читаемому: ANSI, `\\r` как в `docker compose`."""
    text = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', text)
    return text.replace('\r\n', '\n').replace('\r', '')


def circleci_api_latest_jobs(slug: str, branch: str) -> dict:
    """Джобы последнего пайплайна ветки разом — вся цепочка одним вызовом.

    Returns:
        `{'number', 'state', 'revision', 'workflows': {имя: {'status',
        'jobs': {имя: {'status', 'job_number', 'id'}}}}}`;
        пустой dict, если у ветки нет ни одного пайплайна.

    Пайплайн ищет `circleci_api_pipeline` — там же ловушка тегов: релизный
    пайплайн (push тега `v*`) фильтром `branch=` не отдаётся.
    """
    p = circleci_api_pipeline(slug, branch=branch)
    if not p:
        return {}
    out = {'number': p['number'], 'state': p['state'],
           'revision': p.get('vcs', {}).get('revision', ''), 'workflows': {}}
    try:
        wfs = circleci_api_workflows(p['id'])
        # джобы — та же история: в дни инцидентов 404 приходит и с workflow/<uuid>/job
        out['workflows'] = {w['name']: {
            'status': w['status'],
            'jobs': {j['name']: {'status': j['status'],
                                 'job_number': j['job_number'],
                                 'id': j['id']}
                     for j in circleci_api_jobs(w['id'])}
        } for w in wfs}
    except CircleCiNotFound as err:
        # пайплайн есть, данные workflow не читаются — ждущие решают по карточке
        err.pipeline = p
        raise
    return out


def _pipeline_scan(slug: str, filt: str, pages: int, keep) -> dict:
    """Первый пайплайн, который прошёл `keep`, обходом до `pages` страниц (свежие сверху)."""
    token = ''
    for _ in range(max(1, pages)):
        got = circleci_api_pipelines(slug, branch=filt, page_size=100, page_token=token)
        for p in got.get('items') or ():
            if keep(p):
                return p
        token = got.get('next_page_token') or ''
        if not token:
            break
    return {}


def _named(pipeline: dict, name: str) -> bool:
    """Пайплайн именуется `name` веткой или тегом; пустое `name` подходит любому."""
    if not name:
        return True
    vcs = pipeline.get('vcs') or {}
    return name in (vcs.get('branch'), vcs.get('tag'))


def _num(value) -> int:
    """Номер пайплайна числом: в ответе API int, из CLI строка; мусор — 0."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _cli(argv=None):
    ap = ToolArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('cmd', choices=['pipelines', 'pipeline', 'workflows', 'jobs', 'job-log'])
    ap.add_argument('--slug', default='', help='gh/org/repo; пусто — из git-remote каталога')
    ap.add_argument('--branch', default='')
    ap.add_argument('--number', type=int, default=0, help='номер пайплайна для pipeline')
    ap.add_argument('--pipeline', default='', help='uuid пайплайна (не номер)')
    ap.add_argument('--workflow', default='', help='uuid workflow')
    ap.add_argument('--limit', type=int, default=10)
    ap.add_argument('--job', type=int, default=0, help='номер джобы для job-log')
    ap.add_argument('--step', default='', help='подстрока имени шага')
    ap.add_argument('--tail', type=int, default=0, help='последние N строк лога')
    a = ap.parse_args(argv)
    slug = a.slug or circleci_api_slug()

    if a.cmd == 'job-log':
        if not a.job:
            raise SystemExit('--job <номер> обязателен')
        log = circleci_api_job_log(slug, a.job, step=a.step, all_steps=a.step == '')
        if a.tail:
            log = '\n'.join(log.splitlines()[-a.tail:])
        print(log)
        return
    if a.cmd == 'pipeline':
        p = circleci_api_pipeline(slug, branch=a.branch, number=a.number)
        if not p:
            raise SystemExit(f'пайплайна {a.number or a.branch} у {slug} не видно')
        v = p.get('vcs', {})
        print(f"{p['number']} {v.get('branch') or v.get('tag') or '?'} {p['state']} "
              f"{v.get('revision', '')[:7]} {p['id']}")
        return
    if a.cmd == 'pipelines':
        for p in circleci_api_pipelines(slug, branch=a.branch,
                                        page_size=a.limit)['items']:
            v = p.get('vcs', {})
            print(f"{p['number']} {v.get('branch') or v.get('tag') or '?'} "
                  f"{p['state']} {v.get('revision', '')[:7]} {p['id']}")
    elif a.cmd == 'workflows':
        if not a.pipeline:
            raise SystemExit('--pipeline <uuid> обязателен')
        for w in circleci_api_workflows(a.pipeline):
            print(f"{w['name']} {w['status']} {w['id']}")
    else:
        wid = a.workflow
        if not wid:
            got = circleci_api_latest_jobs(slug, a.branch)
            if not got:
                raise SystemExit(f'у ветки {a.branch} нет пайплайнов')
            print(f"пайплайн #{got['number']} {got['state']} {got['revision'][:7]}")
            for name, w in got['workflows'].items():
                for jn, j in w['jobs'].items():
                    print(f"  {jn} {j['status']} #{j['job_number']} {j['id']}")
            return
        for j in circleci_api_jobs(wid):
            print(f"{j['name']} {j['status']} #{j['job_number']} {j['id']}")


if __name__ == '__main__':
    _cli()
