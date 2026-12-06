"""
Jira Cloud REST v3: задача по ключу, поиск по JQL, комментарий — из терминала.

Родился, чтобы агент читал задачи, номера которых ему дают словами, и отвечал
в них комментарием, не открывая браузер.

## Доступ (проверено на protonixltd.atlassian.net, 2026-11)

Ключи — в `.env.local` проекта (`JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`),
читаются `config_env`, в `os.environ` не подмешиваются; переменные окружения
процесса перебивают файл. Авторизация — basic `email:token`.

* **Токен бывает двух видов, и ошибка у них разная.** Классический (без
  scopes) работает на `JIRA_URL`. Scoped-токен на `JIRA_URL` отвечает
  `401 Client must be authenticated` — будто неверный пароль, — а работает
  только через шлюз `https://api.atlassian.com/ex/jira/{cloudId}`. Там же
  токен без Jira-scopes даёт `401 Unauthorized; scope does not match`: почта
  и токен верны, не хватает областей (`read:jira-work`, `write:jira-work`,
  `read:jira-user`). `jira_api_request` пробует прямой адрес, а на 401 —
  шлюз; `cloudId` берётся без авторизации из `{JIRA_URL}/_edge/tenant_info`.
* **Нет задачи и нет прав — один и тот же 404** («Issue does not exist or you
  do not have permission to see it»). Прежде чем решить «нет прав», проверь
  ключ: в git-ветках Cashier задачи зовутся `TIER-1635`, а в Jira это
  `TIER3-1635`. `jira_api_key` переводит по `JIRA_KEY_ALIASES` из env
  (`TIER:TIER3,ABC:ABC2` — знание проекта, в слое его нет).
* **Поиск — `POST /rest/api/3/search/jql`**: старый `/rest/api/3/search`
  Atlassian выключил (410). Пагинация — `nextPageToken`, не `startAt`; поля
  надо перечислить явно, иначе вернутся только id.
* **Описание и комментарии — ADF** (JSON-дерево), не текст. Читаем через
  `jira_api_adf_text`, пишем через `jira_api_text_adf` (абзацы, списки `- `,
  блоки ``` ```, картинки `!имя!`, ссылки `[^файл]` на вложения).
* **В нужный статус путь бывает не соседний** (CAS-1761: из In Progress в Ready for
  QA — только через Code Review и Developer Verification). `jira_api_issue_move`
  сам строит путь: рёбра — из `workflow/search` (Read workflow — админский scope,
  без него fallback на жадный ход вперёд), обязательные поля перехода — из
  `transitions?expand=transitions.fields`, без них Jira отвечает `400 Field … is
  required` уже после частичного прохода.

## Что здесь есть

* `jira_api_env` — url/email/token и псевдонимы ключей из `.env.local`.
* `jira_api_key` — ключ из «TIER-1635», ветки `fix/TIER-1635-x`, ссылки.
* `jira_api_request` — запрос с выбором прямого адреса или шлюза.
* `jira_api_issue` / `jira_api_issue_text` — задача сырым JSON / читаемым текстом;
  в CLI — `issue` и `issue-text` (второе — то же без `--json`, но явно текстом).
* `jira_api_issue_branches` — ветки и PR панели «Development» по всем репозиториям;
  `jira_api_release_gaps` — что дошло до dev/staging, но ещё не в master;
  `jira_api_branches_table` — читаемая таблица.
* `jira_api_issue_qa` — QA задачи для упоминания при выкладке: автор последнего перевода
  в «QA Verified», иначе репортёр (если не владелец токена).
* `jira_api_issue_move` / `jira_api_issue_transitions` — перевод задачи в статус по имени:
  соседний или через промежуточные (BFS по workflow, откатные статусы не пересекает);
  имена, доступные прямо сейчас, — вторым вызовом.
* `jira_api_search` — JQL, свежие сверху.
* `jira_api_comment` — добавить комментарий (⚠ публикация от имени владельца токена).
* `jira_api_prod_pushed` — «@QA I pushed to Prod»: командный обряд выкладки (⚠ публикация).
* `jira_api_attach` — приложить файлы к задаче (⚠ тоже публикация).
* `jira_api_comment_update` / `jira_api_attachments_media` — правка комментария с картинками задачи.
* `jira_api_comment_append` — дописать абзацы в конец комментария, не трогая его тело;
  `[^файл]` в тексте — ссылка на скачивание свежеприложенного файла.
* `jira_api_media_id` — media-uuid вложения для картинки в комментарии (только из 303 `Location`).
* `jira_api_adf_text` / `jira_api_text_adf` — ADF ↔ текст.

CLI:

    python -m jira_.jira_api issue TIER-1635                 # описание + комментарии
    python -m jira_.jira_api issue TIER3-1637 --json         # сырой JSON
    python -m jira_.jira_api issue-text TIER3-1637           # то же читаемым текстом, без --json
    python -m jira_.jira_api branches TIER-1632              # куда ушли ветки задачи
    python -m jira_.jira_api branches TIER-1632 --owner BlackrockM --prefix cashier- --gaps
    python -m jira_.jira_api search 'assignee = currentUser() AND statusCategory != Done'
    python -m jira_.jira_api comment TIER3-1637 'Текст'      # или '-' — текст из stdin
    python -m jira_.jira_api comment TIER3-1637 - --attach a.png b.png   # `!a.png!` в тексте — картинка
    python -m jira_.jira_api comment TIER3-1637 - --edit 256359 --attach c.png  # правка, старые картинки — по имени
    python -m jira_.jira_api comment TIER3-1637 'Отчёт: [^report.pdf]' --append 256359 --attach report.pdf  # дописать в конец, тело комментария целое
    python -m jira_.jira_api prod-pushed CAS-2193 CAS-2197   # «@QA I pushed to Prod» по всем задачам релиза
    python -m jira_.jira_api prod-pushed CAS-2193 --dry      # кого упомянет и что опубликует, не публикуя
    python -m jira_.jira_api move CAS-1761 "Ready for QA" --field "Deployment plan=No" --field Migrations=No --time-spent 4h
    python -m jira_.jira_api myself                          # проверка доступа

`--root` — каталог проекта с `.env.local` (по умолчанию текущий).
"""
import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from tool_.tool_cli import ToolArgumentParser

from config.config import config_env

ISSUE_FIELDS = ['summary', 'status', 'assignee', 'reporter', 'priority', 'issuetype',
                'created', 'updated', 'description', 'comment', 'labels', 'parent']
QA_VERIFIED_STATUS = 'QA Verified'
PROD_PUSHED_TEXT = ' I pushed to Prod'  # командное тело после mention; сверено на CAS-2159, CAS-2193, CAS-2197, TIER3-1606
BRANCH_STATUS_RANK = {'MERGED': 3, 'OPEN': 2, 'DECLINED': 1}  # «лучший» статус ветки в цель; прочее — как OPEN
BRANCH_TASK_SUFFIXES = ('-dev', '-staging')  # feature/X-dev — та же задача, что feature/X (проверено на TIER3-1632)
RELEASE_TARGETS = ('dev', 'staging', 'master')  # колодки таблицы веток и смысл «ещё не выпущено»
BACKWARD_STATUSES = ('Backlog', 'Ready for Dev', 'Dev Paused', 'Reopened')  # к цели сквозь них не едут (CAS-1761)
CATEGORY_RANK = {'new': 0, 'indeterminate': 1, 'done': 2}  # ход «вперёд» — не откат по категории статуса
TIME_FIELD_IDS = ('timespent', 'worklog')  # Time Spent на экране перехода отдаётся через update.worklog
_FIELD_ID_RE = re.compile(r'customfield_\d+|[a-z][a-z0-9]*')  # ключ fields и так уже id поля
_GATEWAY_CACHE: dict = {}


def jira_api_env(root: str = '.') -> dict:
    """Доступ к Jira: `url`, `email`, `token`, `aliases`, `forward` — окружение процесса, иначе `.env.local`.

    `aliases` — из `JIRA_KEY_ALIASES` (`TIER:TIER3,…`), пустой словарь, если не задано.
    `forward` — из `JIRA_FORWARD_STATUSES` (`Code Review,Developer Verification,…`): порядок
    «вперёд» для `jira_api_issue_move`, когда рёбра workflow не читаются; пустой список, если не задано.

    Raises:
        RuntimeError: каких-то ключей нет.
    """
    file_env = config_env(root)
    env = {k: os.environ.get(f'JIRA_{k.upper()}') or file_env.get(f'JIRA_{k.upper()}', '')
           for k in ('url', 'email', 'api_token')}
    missing = [f'JIRA_{k.upper()}' for k, v in env.items() if not v]
    if missing:
        raise RuntimeError(f'нет {", ".join(missing)} ни в окружении, ни в {root}/.env.local')
    raw_aliases = os.environ.get('JIRA_KEY_ALIASES') or file_env.get('JIRA_KEY_ALIASES', '')
    aliases = dict(pair.split(':', 1) for pair in raw_aliases.replace(' ', '').split(',') if ':' in pair)
    raw_forward = os.environ.get('JIRA_FORWARD_STATUSES') or file_env.get('JIRA_FORWARD_STATUSES', '')
    forward = [s for s in (p.strip() for p in raw_forward.split(',')) if s]
    return {'url': env['url'].rstrip('/'), 'email': env['email'], 'token': env['api_token'],
            'aliases': aliases, 'forward': forward}


def jira_api_key(text: str, aliases: dict | None = None) -> str:
    """Ключ задачи из строки: `TIER-1635`, `fix/TIER-1635-foo`, ссылки `/browse/…`.

    Префиксы из `aliases` переводятся (`{'TIER': 'TIER3'}`: `TIER-1635` → `TIER3-1635`).

    Raises:
        ValueError: ключа в строке нет.
    """
    match = re.search(r'\b([A-Z][A-Z0-9]+)-(\d+)\b', text.upper())
    if not match:
        raise ValueError(f'в «{text}» нет ключа задачи вида ABC-123')
    project = (aliases or {}).get(match.group(1), match.group(1))
    return f'{project}-{match.group(2)}'


def jira_api_request(method: str, path: str, body: dict | None = None,
                     params: dict | None = None, env: dict | None = None,
                     timeout: float = 20, product: str = 'jira',
                     raw: bytes | None = None, headers: dict | None = None):
    """Запрос к REST Jira; вернёт разобранный JSON (или None на пустой ответ).

    Сначала прямой `JIRA_URL`, на 401 — шлюз `api.atlassian.com` (scoped-токен);
    удачный вариант запоминается на процесс.

    Args:
        path: путь от корня, напр. `rest/api/3/myself` (Confluence — `wiki/api/v2/...`).
        product: `jira` или `confluence` — у шлюза разные префиксы
            (`/ex/jira/{cloudId}`, `/ex/confluence/{cloudId}`); сайт и токен общие.
        raw, headers: готовое тело (напр. multipart) и свои заголовки вместо JSON `body`.

    Raises:
        RuntimeError: HTTP-ошибка — код и начало ответа в сообщении.
    """
    env = env or jira_api_env()
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, '')})
    tail = path.lstrip('/') + (f'?{query}' if query else '')
    cache_key = (env['url'], product)
    bases = [_GATEWAY_CACHE[cache_key]] if cache_key in _GATEWAY_CACHE else [env['url'], None]
    error = None
    for base in bases:
        base = base or _jira_gateway(env['url'], product)
        try:
            result = _jira_http(method, f'{base}/{tail}', body, env, timeout, raw, headers)
            _GATEWAY_CACHE[cache_key] = base
            return result
        except urllib.error.HTTPError as err:
            error = RuntimeError(f'{err.code} {method} {base}/{tail}: '
                                 f'{err.read().decode(errors="replace")[:300]}')
            if err.code != 401:
                break
    raise error


def jira_api_issue(key: str, env: dict | None = None) -> dict:
    """Задача сырым JSON с полями `ISSUE_FIELDS` (ключ пропускается через `jira_api_key`)."""
    env = env or jira_api_env()
    return jira_api_request('GET', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}",
                            params={'fields': ','.join(ISSUE_FIELDS)}, env=env)


def jira_api_issue_text(issue: dict, base_url: str = '') -> str:
    """Задача читаемым текстом: шапка, описание, комментарии по времени."""
    f = issue.get('fields', {})
    name = lambda user: (user or {}).get('displayName', '—')
    lines = [
        f"{issue['key']}  [{(f.get('issuetype') or {}).get('name', '')}]  {f.get('summary', '')}",
        f"статус: {(f.get('status') or {}).get('name', '')} · исполнитель: {name(f.get('assignee'))}"
        f" · автор: {name(f.get('reporter'))} · приоритет: {(f.get('priority') or {}).get('name', '')}",
        f"создана {f.get('created', '')[:16]} · обновлена {f.get('updated', '')[:16]}",
    ]
    if f.get('parent'):
        lines.append(f"родитель: {f['parent']['key']} {f['parent']['fields'].get('summary', '')}")
    if f.get('labels'):
        lines.append('метки: ' + ', '.join(f['labels']))
    if base_url:
        lines.append(f"{base_url}/browse/{issue['key']}")
    lines += ['', '## Описание', jira_api_adf_text(f.get('description')) or '—']
    comments = (f.get('comment') or {}).get('comments', [])
    lines += ['', f'## Комментарии ({len(comments)})']
    for c in comments:
        lines += ['', f"— {name(c.get('author'))}, {c.get('created', '')[:16]}:",
                  jira_api_adf_text(c.get('body'))]
    return '\n'.join(lines)


def jira_api_issue_branches(key: str, env: dict | None = None) -> list:
    """Ветки и PR, привязанные к задаче (панель «Development») — по всем репозиториям сразу.

    Строка на каждую пару (репозиторий, ветка задачи), отсортированы по репо и
    ветке:
    `{'repo', 'branch', 'targets': {ветка_цели: лучший_статус}, 'open_prs': [...]}`;
    в `targets` статус MERGED > OPEN > DECLINED, `open_prs` — живые PR'ы строки
    (`{'url', 'source', 'target', 'status'}`). Ветки `<name>-dev`/`<name>-staging`
    того же репозитория — та же ветка задачи (в cashier-service-apm dev и staging
    сливали именно через них, TIER3-1632), сворачиваются в строку родительской
    ветки; ветки из данных `branch` без PR'ов дают строку с пустыми `targets`.

    applicationType не захардкожен: какая интеграция подключена — знает summary
    (`rest/dev-status/latest/issue/summary`); в Cashier GitHub прячется под
    `oAuth-com.github.integration.production`, а тип «GitHub» не возвращает ничего
    (сверено живьём 2026-12-02).

    Raises:
        RuntimeError: id задачи не пришёл — панель не опросить.
    """
    env = env or jira_api_env()
    issue = jira_api_request('GET', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}",
                             params={'fields': 'summary'}, env=env) or {}
    issue_id = issue.get('id')
    if not issue_id:
        raise RuntimeError(f'{key}: id задачи не пришёл — панель «Development» не опросить')
    summary = jira_api_request('GET', 'rest/dev-status/latest/issue/summary',
                               params={'issueId': issue_id}, env=env) or {}
    prs = _dev_status_pullrequests(issue_id, summary, env)
    return _branch_rows(prs, _dev_status_branches(issue_id, summary, env))


def jira_api_release_gaps(rows: list, base: str = 'master',
                          from_: tuple = ('dev', 'staging')) -> list:
    """Строки веток, дошедших в `from_` (слитых туда), но не в `base` — «ещё не выпущено».

    Ветки, слитые в `base`, и те, что в `from_` не сливались (например, везде
    DECLINED), в список не попадают.
    """
    return [row for row in rows
            if any(row['targets'].get(t) == 'MERGED' for t in from_)
            and row['targets'].get(base) != 'MERGED']


def jira_api_branches_table(rows: list, owner: str = '', prefix: str = '') -> str:
    """Читаемая таблица `repo | branch | dev | staging | master`; прочие ветки-цели —
    колонками правее. Репозитории вне `owner`/`prefix` — чужие, помечаются `*` и
    остаются видны: к задаче законно привязаны чужие ветки (ng-* другой команды)."""
    if not rows:
        return 'нет связанных веток и PR'
    cols = list(RELEASE_TARGETS) + sorted({t for r in rows for t in r['targets']}
                                          - set(RELEASE_TARGETS))
    head = ['repo', 'branch', *cols]
    table, foreign = [], False
    for r in rows:
        own = _repo_home(r['repo'], owner, prefix)
        foreign = foreign or not own
        table.append([r['repo'].rpartition('/')[2] + ('' if own else '*'), r['branch'],
                      *(r['targets'].get(c) or '—' for c in cols)])
    width = [max(len(str(cells[i])) for cells in [head, *table]) for i in range(len(head))]
    lines = ['  '.join(str(c).ljust(w) for c, w in zip(cells, width)).rstrip()
             for cells in [head, *table]]
    if foreign:
        lines.append('\n* — репозиторий не под --owner/--prefix: чужая команда, '
                     'показан для полноты')
    return '\n'.join(lines)


def jira_api_issue_qa(key: str, env: dict | None = None) -> dict | None:
    """Кого упоминать при выкладке в Прод — `{accountId, displayName}` или None: автор
    последнего перевода задачи в «QA Verified», иначе репортёр — оба, только если это не
    владелец токена.

    ⚠ Владелец токена пропускается и в истории: Хозяин сам переводит статусы своих задач
    (2026-12-02 CAS-2210 в «QA Verified» перевёл он), и упоминание самого себя — не QA.

    История — `rest/api/3/issue/{key}/changelog`, листается сам; у части записей смены
    статуса `author` отсутствует — такая запись пропускается, поиск идёт дальше
    (ad-hoc разбор на этом падал KeyError'ом).
    """
    env = env or jira_api_env()
    issue_key = jira_api_key(key, env['aliases'])
    me = (jira_api_request('GET', 'rest/api/3/myself', env=env) or {}).get('accountId')
    qa = _qa_from_changelog(issue_key, env, skip=me)
    if qa:
        return qa
    issue = jira_api_request('GET', f'rest/api/3/issue/{issue_key}',
                             params={'fields': 'reporter'}, env=env) or {}
    reporter = (issue.get('fields') or {}).get('reporter') or {}
    if not reporter.get('accountId'):
        return None
    if reporter['accountId'] == me:
        return None  # репортёр — сам автор токена: упоминать некого
    return {'accountId': reporter['accountId'],
            'displayName': reporter.get('displayName') or reporter['accountId']}


def jira_api_issue_transitions(key: str, env: dict | None = None) -> list:
    """Имена статусов, куда задача может перейти прямо сейчас (`…/transitions`, `to.name`)."""
    env = env or jira_api_env()
    return [t['to'] for t in _jira_transitions(jira_api_key(key, env['aliases']), env)]


def jira_api_issue_move(key: str, status: str, env: dict | None = None,
                        fields: dict | None = None, update: dict | None = None,
                        max_hops: int = 5) -> bool:
    """Перевести задачу в статус `status`: соседний или через промежуточные (регистр имени не важен).

    Прямой переход ищется в `transitions` текущего статуса; если цели там нет — путь
    строится BFS по рёбрам workflow'а (`workflow/search`, читается один раз, задача
    не двигается), а когда workflow недоступен — жадный ход вперёд по предпочтениям
    `JIRA_FORWARD_STATUSES` (без них — по категории статуса). Сквозь откатные статусы
    `BACKWARD_STATUSES` не едет, если цель — не один из них; глубина — `max_hops` шагов.

    `fields`/`update` — поля экрана перехода (имя или id поля): перед каждым POST
    обязательные поля сверяются с метаданными `expand=transitions.fields`, не хватает
    — `RuntimeError` со списком «Имя» (customfield_…), а не 400 от Jira; простая
    строка для ADF-текстового поля оборачивается в ADF сама. Time Spent отдаётся через
    `update={'worklog': [{'add': {'timeSpent': '4h'}}]}` (в CLI — `--time-spent`).

    False — такого статуса в workflow нет или путь отрезан откатными статусами;
    промежуточный шаг требует незаданных полей — `RuntimeError`, в нём видно, где
    задача остановилась (первые шаги уже сделаны).

    ⚠ Меняет задачу — звать только по прямой просьбе.
    """
    env = env or jira_api_env()
    issue_key = jira_api_key(key, env['aliases'])
    trans = _jira_transitions(issue_key, env)
    hit = _jira_pick(trans, status)
    if hit:
        _jira_post_transition(issue_key, hit, fields, update, env, True, {})
        return True
    info = _jira_issue_info(issue_key, env)
    if info['status'].lower() == status.lower():
        return True  # задача уже там
    known, wf_name = _jira_status_names(env, info['project'], info['type'])
    wf_names, edges = _jira_workflow(env, info['project'], wf_name)
    if status.lower() not in known | wf_names:
        return False  # такого статуса в этом workflow нет — задачу не трогаем
    if any(info['status'].lower() in {f.lower() for f in e['from']} for e in edges):
        path = _jira_bfs_path(info['status'], status, edges, max_hops)
        if path is None:
            return False  # статически достижимо только через откатные статусы
        return _jira_walk(issue_key, info['status'], path, trans, fields, update, env)
    return _jira_greedy(issue_key, info, status, trans, fields, update, env, max_hops)


def _jira_transitions(issue_key: str, env: dict) -> list:
    """Переходы текущего статуса с обязательными полями экрана (`expand=transitions.fields`)."""
    got = jira_api_request('GET', f'rest/api/3/issue/{issue_key}/transitions',
                           params={'expand': 'transitions.fields'}, env=env)
    return [{'id': t.get('id'), 'name': t.get('name', ''),
             'to': (t.get('to') or {}).get('name', ''),
             'category': ((t.get('to') or {}).get('statusCategory') or {}).get('key', ''),
             'screen': _jira_screen(t.get('fields'))}
            for t in (got or {}).get('transitions', []) if isinstance(t, dict)]


def _jira_screen(meta) -> dict:
    """Поля экрана перехода: id → {required, name}; ответ бывает списком либо словарём."""
    if isinstance(meta, dict):
        return {fid: {'required': bool(m.get('required')), 'name': m.get('name') or fid}
                for fid, m in meta.items() if isinstance(m, dict)}
    if isinstance(meta, list):
        return {m.get('fieldId') or m.get('id') or m.get('key'):
                {'required': bool(m.get('required')), 'name': m.get('name') or m.get('label') or ''}
                for m in meta if isinstance(m, dict)}
    return {}


def _jira_pick(trans: list, name: str) -> dict | None:
    return next((t for t in trans if t['to'].lower() == name.lower()), None)


def _jira_issue_info(issue_key: str, env: dict) -> dict:
    """Текущий статус (с категорией), проект и тип задачи — по ним ищется workflow."""
    got = jira_api_request('GET', f'rest/api/3/issue/{issue_key}',
                           params={'fields': 'status,project,issuetype'}, env=env)
    f = (got or {}).get('fields') or {}
    return {'status': (f.get('status') or {}).get('name', ''),
            'category': ((f.get('status') or {}).get('statusCategory') or {}).get('key', ''),
            'project': (f.get('project') or {}).get('key', ''),
            'type': str((f.get('issuetype') or {}).get('id', ''))}


def _jira_status_names(env: dict, project_key: str, type_id: str = '') -> tuple:
    """Имена статусов проекта (все его workflow'ы) и имя workflow этого типа из
    отображения `statuses`; пусто — если отображение не читается (например, 403)."""
    try:
        got = jira_api_request('GET', 'rest/api/3/statuses', env=env)
    except RuntimeError:
        return set(), ''
    names, wf_name = set(), ''
    for proj, types in (got or {}).items() if isinstance(got, dict) else []:
        if project_key and proj.upper() != project_key.upper():
            continue
        for tid, wf in (types or {}).items() if isinstance(types, dict) else []:
            if not isinstance(wf, dict):
                continue
            names |= {s['name'].lower() for s in wf.get('statuses') or []
                      if isinstance(s, dict) and s.get('name')}
            if type_id and str(tid) == str(type_id) and wf.get('name'):
                wf_name = wf['name']
    return names, wf_name


def _jira_workflow(env: dict, project_key: str, wf_name: str = '') -> tuple:
    """Имена статусов и рёбра (`from`/`to` — имена статусов) workflow'а задачи;
    ([], []) — недоступен. Читается один раз, в отличие от BFS по `transitions`,
    где каждый шаг — настоящий перевод задачи."""
    wfs, token = [], None
    for _ in range(10):
        params = {'expand': 'transitions,statuses', 'maxResults': 200,
                  **({'nextPageToken': token} if token else {})}
        try:
            got = jira_api_request('GET', 'rest/api/3/workflow/search', params=params, env=env)
        except RuntimeError:
            break
        if not isinstance(got, dict):
            break
        wfs += [w for w in got.get('workflows') or got.get('values') or [] if isinstance(w, dict)]
        token = got.get('nextPageToken')
        if not token or got.get('isLast'):
            break
    mine = [w for w in wfs if project_key.upper() in
            {p.get('projectKey', '').upper() for p in w.get('projectStatuses') or []
             if isinstance(p, dict)}]
    chosen = (next((w for w in mine if w.get('name', '').lower() == wf_name.lower()), None)
              or (mine[0] if len(mine) == 1 else None) or (wfs[0] if len(wfs) == 1 else None))
    if not chosen:
        return set(), []
    id2name, names = {}, set()

    def collect(items):
        for s in items:
            if isinstance(s, dict):
                if s.get('name'):
                    names.add(s['name'].lower())
                    id2name[str(s.get('id', ''))] = s['name']
                elif s.get('statuses'):
                    collect(s['statuses'])

    collect(chosen.get('statuses') or [])
    for ps in chosen.get('projectStatuses') or []:
        if isinstance(ps, dict):
            collect(ps.get('statuses') or [])
    name_of = lambda x: id2name.get(str(x), str(x))
    edges = []
    for t in chosen.get('transitions') or []:
        if not isinstance(t, dict) or t.get('type') == 'create':
            continue
        frm, to = t.get('from') or [], t.get('to')
        frm = [frm] if isinstance(frm, (str, int)) else list(frm or [])
        to = [to] if isinstance(to, (str, int)) else list(to or [])
        if not frm and t.get('type') == 'global':
            frm = sorted(names)  # global-переход — из любого статуса
        edges.append({'from': [name_of(f) for f in frm], 'to': [name_of(x) for x in to]})
    return names, edges


def _jira_bfs_path(cur: str, target: str, edges: list, max_hops: int) -> list | None:
    """Кратчайший путь статусов (без `cur`, с `target`) по рёбрам workflow'а; None — недостижимо.
    Сквозь `BACKWARD_STATUSES` не проходит, если цель — не один из них."""
    adj, disp = {}, {}
    for e in edges:
        for f in e['from']:
            for to in e['to']:
                disp[f.lower()], disp[to.lower()] = f, to
                adj.setdefault(f.lower(), set()).add(to.lower())
    blocked = {s.lower() for s in BACKWARD_STATUSES if s.lower() != target.lower()}
    queue, seen = [(cur.lower(), [])], {cur.lower()}
    while queue:
        st, path = queue.pop(0)
        if len(path) >= max_hops:
            continue
        for nxt in sorted(adj.get(st, ())):
            if nxt in seen or nxt in blocked:
                continue
            if nxt == target.lower():
                return [disp[p] for p in path] + [disp[nxt]]
            seen.add(nxt)
            queue.append((nxt, path + [nxt]))
    return None


def _jira_walk(issue_key: str, cur: str, path: list, trans0: list, fields, update,
               env: dict) -> bool:
    """Пройти запланированный путь шаг за шагом; обязательные поля сверяются до каждого POST."""
    walked, trans, state = [cur], trans0, {}
    for i, nxt in enumerate(path):
        if i:
            trans = _jira_transitions(issue_key, env)
        t = _jira_pick(trans, nxt)
        if not t:
            raise RuntimeError(f'из «{walked[-1]}» не нашлось перехода в «{nxt}» '
                               f'(пройдено: {" → ".join(walked)})')
        _jira_post_transition(issue_key, t, fields, update, env, i == len(path) - 1, state,
                              at=walked[-1])
        walked.append(t['to'])
    return True


def _jira_greedy(issue_key: str, info: dict, target: str, trans: list, fields, update,
                 env: dict, max_hops: int) -> bool:
    """Workflow недоступен — шаг за шагом вперёд: без отката по категории статуса,
    без откатных статусов и без повторов; предпочтения — `JIRA_FORWARD_STATUSES`."""
    hint = [s.lower() for s in (env.get('forward') or [])]
    blocked = {s.lower() for s in BACKWARD_STATUSES if s.lower() != target.lower()}
    cur, walked, visited = info['status'], [info['status']], {info['status'].lower()}
    rank, state = CATEGORY_RANK.get(info['category'], 1), {}
    for _ in range(max_hops):
        hit = _jira_pick(trans, target)
        if hit:
            _jira_post_transition(issue_key, hit, fields, update, env, True, state, at=cur)
            return True
        options = [t for t in trans if t['to'].lower() not in visited
                   and t['to'].lower() not in blocked
                   and CATEGORY_RANK.get(t['category'], 1) >= rank]
        if not options:
            raise RuntimeError(f'из «{cur}» хода вперёд нет; остановлено в «{cur}», пройдено: '
                               f'{" → ".join(walked)}; куда вообще можно: '
                               f'{", ".join(sorted(t["to"] for t in trans)) or "—"}')
        best = min(options, key=lambda t: (hint.index(t['to'].lower()) if t['to'].lower() in hint
                                           else len(hint), -CATEGORY_RANK.get(t['category'], 1),
                                           t['to'].lower()))
        _jira_post_transition(issue_key, best, fields, update, env, False, state, at=cur)
        cur, rank = best['to'], CATEGORY_RANK.get(best['category'], 1)
        visited.add(cur.lower())
        walked.append(cur)
        trans = _jira_transitions(issue_key, env)
    raise RuntimeError(f'до «{target}» не дошёл за {max_hops} шагов; остановлено в «{cur}», '
                       f'пройдено: {" → ".join(walked)}')


def _jira_post_transition(issue_key: str, t: dict, fields: dict | None, update: dict | None,
                          env: dict, final: bool, state: dict, at: str = '') -> None:
    """POST перехода: сперва сверка обязательных полей экрана — ошибку даём сами, не 400 от Jira.
    Промежуточному шагу уходят только обязательные для него поля (worklog — один раз), финалу — все."""
    required = {fid: m for fid, m in t['screen'].items() if m.get('required')}
    given = {}
    if fields:
        if 'meta' not in state:
            state['meta'] = _jira_field_meta(env)
        given = _jira_resolve_fields(fields, state['meta'])
    sent = {fid: v for fid, v in given.items() if final or fid in required}
    missing = [f'«{m.get("name") or fid}» ({fid})' for fid, m in required.items()
               if fid not in given and not (_jira_is_time(fid, m) and _jira_has_worklog(update))]
    if missing:
        raise RuntimeError(f'переход «{t["name"]}» в «{t["to"]}» требует поля: ' + ', '.join(missing) +
                           '; передай fields/update (в CLI — --field "Имя=значение", --time-spent 4h)' +
                           (f' — остановлено в «{at}»' if at else ''))
    body = {'transition': {'id': t['id']}}
    if sent:
        body['fields'] = sent
    if update and (final or any(_jira_is_time(fid, m) for fid, m in required.items())) \
            and not state.get('update_sent'):
        body['update'] = update
        state['update_sent'] = True
    jira_api_request('POST', f'rest/api/3/issue/{issue_key}/transitions', body=body, env=env)


def _jira_field_meta(env: dict) -> dict:
    """Поля сайта: id → {name, type} и имя → id (`rest/api/3/field`)."""
    by_id, by_name = {}, {}
    for f in jira_api_request('GET', 'rest/api/3/field', env=env) or []:
        if not isinstance(f, dict) or not f.get('id'):
            continue
        schema = f.get('schema') or {}
        by_id[f['id']] = {'name': f.get('name', ''), 'type': schema.get('type') or '',
                          'custom': schema.get('custom') or '', 'system': schema.get('system') or ''}
        if f.get('name'):
            by_name[f['name'].strip().lower()] = f['id']
    return {'by_id': by_id, 'by_name': by_name}


def _jira_resolve_fields(fields: dict, meta: dict) -> dict:
    """Имена полей → id; простую строку приводит к форме, которую ждёт тип поля.

    Многострочное текстовое (`…:textarea`, системные `description`/`environment`) — в ADF:
    с текстом прямо Jira отвечает 400 «Operation value must be an Atlassian Document».
    `resolution`/`priority` — `{'name': …}`, выпадающий список (`option`) — `{'value': …}`:
    голой строкой Jira отвечает 400 «Specify the Resolution (id or name)». Признак берётся
    из `schema` поля (`rest/api/3/field`): тип textarea там `string` + `custom`, не свой тип.
    """
    out = {}
    for name, value in fields.items():
        fid = name if name in meta['by_id'] else meta['by_name'].get(name.strip().lower(), '')
        if not fid and not _FIELD_ID_RE.fullmatch(name):
            raise RuntimeError(f'поле «{name}» не найдено среди полей сайта — передай его id '
                               f'(customfield_NNNNN)')
        fid = fid or name
        out[fid] = _jira_field_value(value, meta['by_id'].get(fid, {}))
    return out


def _jira_field_value(value, schema: dict):
    """Строку — в форму поля по его схеме (см. `_jira_resolve_fields`); не строку — как есть."""
    if not isinstance(value, str):
        return value
    kind = schema.get('type', '')
    if (schema.get('custom', '').endswith(':textarea')
            or schema.get('system') in ('description', 'environment')):
        return jira_api_text_adf(value)
    if kind in ('resolution', 'priority'):
        return {'name': value}
    if kind == 'option':
        return {'value': value}
    return value


def _jira_is_time(fid: str, meta: dict) -> bool:
    name = (meta.get('name') or '').lower()
    return fid.lower() in TIME_FIELD_IDS or 'time spent' in name or 'worklog' in name


def _jira_has_worklog(update: dict | None) -> bool:
    return any((e.get('add') or {}).get('timeSpent') or (e.get('add') or {}).get('timeSpentSeconds')
               for e in (update or {}).get('worklog', []) if isinstance(e, dict))


def jira_api_search(jql: str, fields: list | None = None, limit: int = 50,
                    env: dict | None = None) -> list:
    """Задачи по JQL (до `limit`), листает `nextPageToken` сам."""
    issues, token = [], None
    while len(issues) < limit:
        body = {'jql': jql, 'maxResults': min(100, limit - len(issues)),
                'fields': fields or ['summary', 'status', 'assignee', 'updated']}
        if token:
            body['nextPageToken'] = token
        page = jira_api_request('POST', 'rest/api/3/search/jql', body=body, env=env)
        issues += page.get('issues', [])
        token = page.get('nextPageToken')
        if not token or page.get('isLast'):
            break
    return issues


def jira_api_comment(key: str, text: str, env: dict | None = None,
                     media: dict | None = None) -> dict:
    """Добавить комментарий к задаче; вернёт созданный комментарий (`id`, `self`).

    `media` — {имя файла: media-uuid} для строк `!имя!` в тексте (см. `jira_api_text_adf`);
    собирается `jira_api_attach` + `jira_api_media_id`, CLI делает это сам (`--attach`).

    ⚠ Публикация от имени владельца токена — звать только по прямой просьбе.
    """
    env = env or jira_api_env()
    return jira_api_request('POST', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}/comment",
                            body={'body': jira_api_text_adf(text, media)}, env=env)


def jira_api_comment_update(key: str, comment_id: str, text: str, env: dict | None = None,
                            media: dict | None = None) -> dict:
    """Заменить текст комментария целиком (`PUT …/comment/{id}`); правило `!имя!` то же.

    ⚠ Правка опубликованного — тоже публикация. Картинки прежней версии не
    подтягиваются сами: их имена должны быть в `media` (`jira_api_attachments_media`).
    """
    env = env or jira_api_env()
    return jira_api_request('PUT', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}/comment/{comment_id}",
                            body={'body': jira_api_text_adf(text, media)}, env=env)


def jira_api_comment_append(key: str, comment_id: str, text: str, paths: list | None = None,
                            env: dict | None = None) -> dict:
    """Дописать абзацы в конец комментария, оставив его тело как было; вернёт изменённый комментарий.

    `jira_api_comment_update` переписывает комментарий целиком и теряет прежнее
    оформление (картинки, списки); здесь — GET `rest/api/3/issue/{key}/comment/{id}`,
    к `body.content` дописываются абзацы из `text` (`jira_api_text_adf`) и тело
    возвращается PUT'ом. `paths` сперва крепятся к задаче (`jira_api_attach`):
    `!имя!` в `text` — картинка из этих загрузок, `[^имя]` — ссылка на URL скачивания
    вложения (`content` ответа attach — так же делают репорт-тулы Cashier с PDF).
    Если имени из `text` нет среди `paths` — `RuntimeError` до всякой публикации.

    Ищут словами: дописать ссылку на отчёт в конец комментария с картинками; appending a
    report link to the end of an existing Jira comment.

    ⚠ Правка опубликованного комментария и вложение файлов — тоже публикация.
    """
    env = env or jira_api_env()
    issue_key = jira_api_key(key, env['aliases'])
    want_media = set(re.findall(r'^\s*!([^!\n]+)!\s*$', text, re.M))
    want_links = set(re.findall(r'\[\^([^\]]+)\]', text))
    given = {os.path.basename(p) for p in paths or []}
    missing = sorted((want_media | want_links) - given)
    if missing:
        raise RuntimeError(f'{issue_key}: нет вложений {", ".join(missing)} среди приложенных — '
                           f'приложи их этим же вызовом (в CLI — --append ID --attach файл)')
    attached = jira_api_attach(issue_key, paths, env) if paths else []
    by_name = {a['filename']: a for a in attached}
    media = {n: jira_api_media_id(by_name[n]['id'], env) for n in want_media}
    links = {n: by_name[n]['content'] for n in want_links}
    tail = f"rest/api/3/issue/{issue_key}/comment/{comment_id}"
    got = jira_api_request('GET', tail, env=env) or {}
    body = got.get('body') or {'type': 'doc', 'version': 1}
    merged = {**body, 'content': list(body.get('content') or [])
                             + list(jira_api_text_adf(text, media, links)['content'])}
    return jira_api_request('PUT', tail, body={'body': merged}, env=env)


def jira_api_prod_pushed(key: str, mention: dict | str | None = None, env: dict | None = None,
                         dry: bool = False) -> dict:
    """Опубликовать в задаче «@QA I pushed to Prod» — так команда отмечает выкладку в Прод.

    Тело комментария — ровно упоминание QA и текст ` I pushed to Prod`, без точки и без
    других слов (так в CAS-2159, CAS-2193, CAS-2197, TIER3-1606). `mention` —
    `{accountId, displayName}` или просто accountId (имя доуточнится `rest/api/3/user`);
    без него QA ищется сам — `jira_api_issue_qa`. `dry` — собрать и вернуть, не публикуя.
    Вернёт `{'key', 'qa', 'text', 'comment'}`, на `dry` комментарий — None.

    ⚠ Публикация от имени владельца токена — звать только по прямой просьбе.

    Raises:
        RuntimeError: QA не найден и `mention` не дан — без упоминания не публикует.
    """
    env = env or jira_api_env()
    issue_key = jira_api_key(key, env['aliases'])
    if isinstance(mention, str):
        mention = _user_get_by(mention, env)
    qa = mention or jira_api_issue_qa(issue_key, env)
    if not qa:
        raise RuntimeError(f'{issue_key}: QA не найден — передай mention=<accountId> '
                           f'(в CLI: --mention <accountId>)')
    text = f"[~accountid:{qa['accountId']}|{qa.get('displayName') or qa['accountId']}]{PROD_PUSHED_TEXT}"
    return {'key': issue_key, 'qa': qa, 'text': text,
            'comment': None if dry else jira_api_comment(issue_key, text, env)}


def jira_api_issue_create(project: str, summary: str, description: str = '',
                          issue_type: str = 'Task', assign_me: bool = True,
                          fields: dict | None = None, env: dict | None = None,
                          attach: list | None = None) -> dict:
    """Завести задачу; вернёт `{'id', 'key', 'self'}` созданной.

    `description` — обычный текст (абзацы через пустую строку, разметка `jira_api_text_adf`).
    `attach` — пути картинок: крепятся к задаче, и строки `!имя файла!` описания становятся
    картинками **в самом описании** (`jira_api_issue_describe`) — просто приложенные файлы в
    описании не видны (CAS-2214, 03.12). `assign_me` — исполнитель = владелец токена;
    `fields` — дополнительные поля как есть (`priority`, `labels`, …).

    Ищут словами: завести задачу в jira со скриншотами; баг с картинками в описании.

    ⚠ Публикация от имени владельца токена — звать только по прямой просьбе.
    """
    env = env or jira_api_env()
    body = {'project': {'key': project}, 'summary': summary, 'issuetype': {'name': issue_type}}
    if description:
        body['description'] = jira_api_text_adf(description)
    if assign_me:
        body['assignee'] = {'accountId': jira_api_request('GET', 'rest/api/3/myself', env=env)['accountId']}
    body.update(fields or {})
    created = jira_api_request('POST', 'rest/api/3/issue', body={'fields': body}, env=env)
    if attach:
        jira_api_attach(created['key'], attach, env=env)
        if description:
            jira_api_issue_describe(created['key'], description, env=env)
    return created


def jira_api_issue_describe(key: str, text: str, env: dict | None = None) -> dict:
    """Заменить описание задачи; строки `!имя файла!` — картинки из вложений задачи.

    Описание хранится в ADF: картинка там — узел `media` с media-uuid вложения, а не имя
    файла, поэтому сначала крепят (`jira_api_attach`), потом описывают. Имени нет среди
    вложений — ошибка, а не тихая строка `!имя!` в тексте.

    Ищут словами: вставить картинки в описание задачи jira; скриншоты в description;
    поправить описание задачи.

    ⚠ Публикация от имени владельца токена — звать только по прямой просьбе.
    """
    env = env or jira_api_env()
    names = set(re.findall(r'^\s*!([^!\n]+)!\s*$', text, re.M))
    media = jira_api_attachments_media(key, env) if names else {}
    missing = sorted(names - set(media))
    if missing:
        raise RuntimeError(f'{key}: нет вложений {", ".join(missing)} — сначала jira_api_attach')
    return jira_api_request('PUT', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}",
                            body={'fields': {'description': jira_api_text_adf(text, media)}}, env=env)


def jira_api_attachments_media(key: str, env: dict | None = None) -> dict:
    """{имя файла: media-uuid} для всех вложений задачи — чтобы снова вставить их в текст."""
    env = env or jira_api_env()
    issue = jira_api_request('GET', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}",
                             params={'fields': 'attachment'}, env=env)
    return {a['filename']: jira_api_media_id(a['id'], env) for a in issue['fields']['attachment']}


def jira_api_media_id(attachment_id: str, env: dict | None = None) -> str:
    """UUID файла в Media Services по id вложения — его ждёт ADF-узел `media`.

    В метаданных вложения (`rest/api/3/attachment/{id}`) этого UUID нет. Он есть
    только в `Location` ответа 303 на `rest/api/3/attachment/content/{id}`
    (`…api.media.atlassian.com/file/<uuid>/binary…`), поэтому редирект не выполняем.
    С `?redirect=false` Jira отдаёт сам файл — UUID не узнать.
    """
    env = env or jira_api_env()
    jira_api_request('GET', 'rest/api/3/myself', env=env)  # выбрать прямой адрес или шлюз
    base = _GATEWAY_CACHE[(env['url'], 'jira')]
    auth = base64.b64encode(f"{env['email']}:{env['token']}".encode()).decode()

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = urllib.request.Request(f'{base}/rest/api/3/attachment/content/{attachment_id}',
                                 headers={'Authorization': f'Basic {auth}'})
    try:
        urllib.request.build_opener(_NoRedirect).open(req, timeout=20)
    except urllib.error.HTTPError as err:
        match = re.search(r'/file/([0-9a-f-]{36})/', err.headers.get('Location') or '')
        if err.code in (301, 302, 303, 307) and match:
            return match.group(1)
        raise RuntimeError(f'{err.code} attachment/content/{attachment_id}: нет media-uuid в Location')
    raise RuntimeError(f'attachment/content/{attachment_id}: ждали 303, пришёл файл')


def jira_api_download(key: str, out_dir: str, names: list | None = None,
                      env: dict | None = None) -> list:
    """Скачать вложения задачи в `out_dir`; вернёт пути сохранённых файлов.

    `names` — имена файлов (подстрока, без регистра); пусто — все вложения.
    Файл берётся по `rest/api/3/attachment/content/{id}?redirect=false`: так Jira отдаёт
    само содержимое, а не 303 на Media Services (тот требует другую авторизацию).
    ⚠ Вложения задач нередко несут креды (staging info) — каталог только локальный,
    права 600, в git и отчёты не класть.
    """
    env = env or jira_api_env()
    issue = jira_api_request('GET', f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}",
                             params={'fields': 'attachment'}, env=env)
    wanted = [n.lower() for n in names or []]
    jira_api_request('GET', 'rest/api/3/myself', env=env)  # выбрать прямой адрес или шлюз
    base = _GATEWAY_CACHE[(env['url'], 'jira')]
    auth = base64.b64encode(f"{env['email']}:{env['token']}".encode()).decode()
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    saved = []
    for att in issue['fields']['attachment']:
        name = att['filename']
        if wanted and not any(w in name.lower() for w in wanted):
            continue
        req = urllib.request.Request(
            f"{base}/rest/api/3/attachment/content/{att['id']}?redirect=false",
            headers={'Authorization': f'Basic {auth}'})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
        path = os.path.join(out_dir, os.path.basename(name))
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as fh:
            fh.write(data)
        saved.append(path)
    return saved


def jira_api_attach(key: str, paths: list, env: dict | None = None) -> list:
    """Приложить файлы к задаче; вернёт список вложений (`id`, `filename`, `content`).

    ⚠ Публикация: вложение видно всем, кто видит задачу, — звать только по просьбе.
    Multipart на `rest/api/3/issue/{key}/attachments` с `X-Atlassian-Token: no-check`
    (без него Jira отвечает 403 XSRF check failed).

    ⚠ Каждый файл — своим запросом: семь кадров (~800 КБ) одним телом повисли на 5+ минут
    без ответа (таймаут urllib — на чтение сокета, а не на весь запрос), а по одному те же
    файлы ушли за 1–2 с каждый (CAS-2214, 03.12).
    """
    env = env or jira_api_env()
    path = f"rest/api/3/issue/{jira_api_key(key, env['aliases'])}/attachments"
    attached = []
    for file in paths:
        raw, headers = jira_api_multipart([file])
        attached += jira_api_request('POST', path, env=env, timeout=60, raw=raw, headers=headers) or []
    return attached


def jira_api_multipart(paths: list) -> tuple:
    """Тело multipart (поле `file` на каждый путь) и заголовки для загрузки вложений Atlassian.

    Общая для Jira (`issue/{key}/attachments`) и Confluence (`content/{id}/child/attachment`):
    обоим нужен `X-Atlassian-Token: no-check`, иначе 403 XSRF check failed.

    Returns:
        `(raw, headers)` — готовые аргументы `jira_api_request(..., raw=, headers=)`.
    """
    boundary = 'jira-api-' + base64.b16encode(os.urandom(8)).decode().lower()
    parts = []
    for path in paths:
        name = os.path.basename(path)
        with open(path, 'rb') as fh:
            payload = fh.read()
        mime = {'.png': 'image/png', '.pdf': 'application/pdf'}.get(
            os.path.splitext(name.lower())[1], 'application/octet-stream')
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                     f'filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'.encode() + payload + b'\r\n')
    raw = b''.join(parts) + f'--{boundary}--\r\n'.encode()
    return raw, {'Content-Type': f'multipart/form-data; boundary={boundary}',
                 'X-Atlassian-Token': 'no-check'}


def jira_api_adf_text(node) -> str:
    """ADF (описание, комментарий) → простой текст; None → ''."""
    if not node:
        return ''
    if isinstance(node, str):
        return node
    return _jira_adf_walk(node).strip()


def jira_api_text_adf(text: str, media: dict | None = None, links: dict | None = None) -> dict:
    """Текст → ADF-документ: абзацы по пустой строке, `- ` — список, ``` — код.

    Строка `!имя!` (имя из `media`) — картинка (`mediaSingle`); внутри строки
    `[~accountid:ID|Имя]` — упоминание (Jira уведомит человека, как при «@Имя» в
    браузере), `[текст](url)` и голый `https://…` — ссылка, `` `…` `` — код.
    `[^имя]` (имя из `links`, имя → URL скачивания вложения) — ссылка на файл;
    имени в `links` нет — placeholder остаётся текстом, не ссылкой в никуда.
    """
    media = media or {}
    content, para, items = [], [], []
    lines = text.splitlines()
    i = 0

    def flush():
        if para:
            inline = []
            for n, line in enumerate(para):
                if n:
                    inline.append({'type': 'hardBreak'})
                inline.extend(_jira_inline(line, links))
            content.append({'type': 'paragraph', 'content': inline})
            para.clear()
        if items:
            content.append({'type': 'bulletList', 'content': [
                {'type': 'listItem', 'content': [
                    {'type': 'paragraph', 'content': _jira_inline(it, links)}]}
                for it in items]})
            items.clear()

    while i < len(lines):
        line = lines[i]
        if line.startswith('```'):
            flush()
            lang, code = line[3:].strip(), []
            i += 1
            while i < len(lines) and not lines[i].startswith('```'):
                code.append(lines[i])
                i += 1
            block = {'type': 'codeBlock', 'content': [{'type': 'text', 'text': '\n'.join(code) or ' '}]}
            if lang:
                block['attrs'] = {'language': lang}
            content.append(block)
        elif re.fullmatch(r'!(.+)!', line.strip()) and line.strip()[1:-1] in media:
            flush()
            content.append({'type': 'mediaSingle', 'attrs': {'layout': 'align-start'}, 'content': [
                {'type': 'media', 'attrs': {'type': 'file', 'id': media[line.strip()[1:-1]],
                                            'collection': '', 'alt': line.strip()[1:-1]}}]})
        elif re.match(r'^\s*[-*] ', line):
            if para:
                flush()
            items.append(re.sub(r'^\s*[-*] ', '', line))
        elif not line.strip():
            flush()
        else:
            if items:
                flush()
            para.append(line)
        i += 1
    flush()
    return {'type': 'doc', 'version': 1, 'content': content}


def _jira_inline(line: str, links: dict | None = None) -> list:
    """Строка → ADF-узлы: текст, упоминания, ссылки и код.

    `[~accountid:ID|Имя]` — упоминание; `[текст](https://…)` и голый `https://…` —
    ссылка (иначе Jira показывает адрес простым текстом, по нему не кликнуть);
    `[^имя]` — ссылка на вложение из `links` (URL берётся из `content` ответа
    `jira_api_attach`, как в репорт-туле Cashier); `` `…` `` — моноширинный код.
    """
    pattern = re.compile(r'\[~accountid:([^|\]]+)\|([^\]]+)\]'
                         r'|\[([^\]]+)\]\((https?://[^)\s]+)\)'
                         r'|\[\^([^\]]+)\]'
                         r'|`([^`]+)`'
                         r'|(https?://[^\s<>"]+[^\s<>".,;:!?)])')
    nodes, pos = [], 0
    for m in pattern.finditer(line):
        if m.start() > pos:
            nodes.append({'type': 'text', 'text': line[pos:m.start()]})
        if m.group(1):
            nodes.append({'type': 'mention', 'attrs': {'id': m.group(1), 'text': '@' + m.group(2)}})
        elif m.group(3):
            nodes.append({'type': 'text', 'text': m.group(3),
                          'marks': [{'type': 'link', 'attrs': {'href': m.group(4)}}]})
        elif m.group(5):
            href = (links or {}).get(m.group(5))
            if href:
                nodes.append({'type': 'text', 'text': m.group(5),
                              'marks': [{'type': 'link', 'attrs': {'href': href}}]})
            else:
                nodes.append({'type': 'text', 'text': m.group(0)})
        elif m.group(6):
            nodes.append({'type': 'text', 'text': m.group(6), 'marks': [{'type': 'code'}]})
        else:
            nodes.append({'type': 'text', 'text': m.group(7),
                          'marks': [{'type': 'link', 'attrs': {'href': m.group(7)}}]})
        pos = m.end()
    if pos < len(line):
        nodes.append({'type': 'text', 'text': line[pos:]})
    return nodes


def _jira_http(method, url, body, env, timeout, raw=None, headers=None):
    auth = base64.b64encode(f"{env['email']}:{env['token']}".encode()).decode()
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': f'Basic {auth}', 'Accept': 'application/json',
        **({'Content-Type': 'application/json'} if data and raw is None else {}),
        **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def _jira_gateway(url, product='jira'):
    with urllib.request.urlopen(f'{url}/_edge/tenant_info', timeout=10) as resp:
        cloud_id = json.loads(resp.read())['cloudId']
    return f'https://api.atlassian.com/ex/{product}/{cloud_id}'


def _jira_adf_walk(node) -> str:
    kind, attrs = node.get('type'), node.get('attrs') or {}
    if kind == 'text':
        text = node.get('text', '')
        for mark in node.get('marks', []):
            if mark.get('type') == 'link' and mark.get('attrs', {}).get('href') not in (None, text):
                text = f"{text} ({mark['attrs']['href']})"
            elif mark.get('type') == 'code':
                text = f'`{text}`'
        return text
    if kind == 'hardBreak':
        return '\n'
    if kind == 'mention':
        return attrs.get('text', '@?')
    if kind in ('inlineCard', 'blockCard', 'embedCard'):
        return attrs.get('url', '')
    if kind == 'emoji':
        return attrs.get('text') or attrs.get('shortName', '')
    # Картинка с именем файла (`alt`) читается как `!имя!` — той же разметкой, что пишет
    # `jira_api_text_adf`: «прочитать описание → дописать → `jira_api_issue_describe`» картинки
    # не теряет (CAS-2214: две потерялись, пока здесь было «[вложение]»).
    if kind == 'media':
        return f"!{attrs['alt']}!" if attrs.get('alt') else '[вложение]'
    if kind in ('mediaSingle', 'mediaGroup') and not node.get('content'):
        return '[вложение]'
    inner = ''.join(_jira_adf_walk(c) for c in node.get('content', []))
    if kind == 'mediaSingle' or kind == 'mediaGroup':
        return f'{inner}\n\n'
    if kind == 'codeBlock':
        return f"```{attrs.get('language', '')}\n{inner}\n```\n\n"
    if kind == 'heading':
        return '#' * attrs.get('level', 2) + ' ' + inner + '\n\n'
    if kind == 'listItem':
        return '- ' + inner.strip().replace('\n', '\n  ') + '\n'
    if kind in ('bulletList', 'orderedList'):
        return inner + '\n'
    if kind == 'tableRow':
        return '| ' + ' | '.join(_jira_adf_walk(c).strip() for c in node.get('content', [])) + ' |\n'
    if kind in ('paragraph', 'blockquote', 'panel', 'table', 'rule'):
        return (inner if kind != 'rule' else '---') + ('\n' if kind == 'table' else '\n\n')
    return inner


def _qa_from_changelog(issue_key: str, env: dict, skip: str | None = None) -> dict | None:
    """Автор последнего перевода в `QA_VERIFIED_STATUS` по истории задачи; листает сам.

    Идём по всем страницам и помним последнюю удачную находку: записи идут старые → новые,
    без `author` записи пропускаем (бывают), искать дальше нельзя — «последний» перевод
    мог оказаться и в следующей странице.
    """
    found, start = None, 0
    while True:
        page = jira_api_request('GET', f'rest/api/3/issue/{issue_key}/changelog',
                                params={'startAt': start, 'maxResults': 100}, env=env) or {}
        values = page.get('values') or []
        for record in values:
            for item in record.get('items', []):
                author = item.get('author') or record.get('author')
                if (item.get('field') == 'status' and item.get('toString') == QA_VERIFIED_STATUS
                        and author and author.get('accountId') and author['accountId'] != skip):
                    found = {'accountId': author['accountId'],
                             'displayName': author.get('displayName') or author['accountId']}
        start += len(values)
        if not values or page.get('isLast') is True or (page.get('total') and start >= page['total']):
            break
    return found


def _dev_status_types(summary: dict, kind: str) -> list:
    """applicationType'ы с данными `kind` (`pullrequest` — PR'ы, `branch` — ветки) из summary
    панели «Development»: не угадываем, читаем — «GitHub» там живёт под своим id."""
    # Живой ответ Jira Cloud (2026-12-02): `{"summary": {"pullrequest": {"byInstanceType": …}}}`.
    for body in (summary.get('summary') or {}, summary.get('response') or summary.get('data') or {},
                 summary):
        section = body.get(kind)
        if isinstance(section, dict) and 'byInstanceType' in section:
            return list(section['byInstanceType'] or {})
    return []


def _dev_status_pullrequests(issue_id: str, summary: dict, env: dict) -> list:
    """PR'ы, привязанные к задаче: `detail[].pullRequests[]` каждого applicationType из summary."""
    prs = []
    for app_type in _dev_status_types(summary, 'pullrequest'):
        got = jira_api_request('GET', 'rest/dev-status/latest/issue/detail', env=env,
                               params={'issueId': issue_id, 'applicationType': app_type,
                                       'dataType': 'pullrequest'}) or {}
        for part in got.get('detail') or []:
            repo = (part.get('repository') or {}).get('name') or ''
            for pr in part.get('pullRequests') or []:
                source = (pr.get('source') or {}).get('branch') or ''
                if source:
                    prs.append({'repo': pr.get('repositoryName') or repo, 'source': source,
                                'target': (pr.get('destination') or {}).get('branch') or '',
                                'status': pr.get('status') or '', 'url': pr.get('url') or ''})
    return prs


def _dev_status_branches(issue_id: str, summary: dict, env: dict) -> list:
    """Ветки без PR'ов (`dataType=branch`); типы — из секции `branch`, а секции нет —
    те же, что у PR'ов (иначе ветки панели до нас не дошли бы)."""
    types = _dev_status_types(summary, 'branch') or _dev_status_types(summary, 'pullrequest')
    branches = []
    for app_type in types:
        got = jira_api_request('GET', 'rest/dev-status/latest/issue/detail', env=env,
                               params={'issueId': issue_id, 'applicationType': app_type,
                                       'dataType': 'branch'}) or {}
        for part in got.get('detail') or []:
            repo = (part.get('repository') or {}).get('name') or ''
            for br in part.get('branches') or []:
                if br.get('name'):
                    branches.append({'repo': (br.get('repository') or {}).get('name') or repo,
                                     'name': br['name']})
    return branches


def _branch_rows(prs: list, branches: list) -> list:
    """Группировка PR'ов и веток в строки (репозиторий, ветка задачи); служебные
    `<name>-dev`/`<name>-staging` сворачиваются в родителя, когда он есть в данных."""
    known = {(p['repo'], p['source']) for p in prs} | {(b['repo'], b['name']) for b in branches}

    def canon(repo: str, branch: str) -> str:
        for suffix in BRANCH_TASK_SUFFIXES:
            if branch.endswith(suffix) and (repo, branch[:-len(suffix)]) in known:
                return branch[:-len(suffix)]
        return branch

    rows: dict = {}
    listed_open: dict = {}

    def row(repo: str, branch: str) -> dict:
        key = (repo, branch)
        if key not in rows:
            rows[key] = {'repo': repo, 'branch': branch, 'targets': {}, 'open_prs': []}
            listed_open[key] = set()
        return rows[key]

    for pr in prs:
        r = row(pr['repo'], canon(pr['repo'], pr['source']))
        best = r['targets'].get(pr['target'])
        if best is None or BRANCH_STATUS_RANK.get(pr['status'], 2) > BRANCH_STATUS_RANK.get(best, 2):
            r['targets'][pr['target']] = pr['status']
        if pr['status'] not in ('MERGED', 'DECLINED'):  # живой PR — показываем ссылкой
            seen = pr['url'] or (pr['source'], pr['target'], pr['status'])
            if seen not in listed_open[(pr['repo'], r['branch'])]:
                listed_open[(pr['repo'], r['branch'])].add(seen)
                r['open_prs'].append({'url': pr['url'], 'source': pr['source'],
                                      'target': pr['target'], 'status': pr['status']})
    for br in branches:
        row(br['repo'], canon(br['repo'], br['name']))
    return [rows[k] for k in sorted(rows)]


def _repo_home(repo: str, owner: str, prefix: str) -> bool:
    """Свой ли репозиторий: владелец до слэша — `owner`, имя после слэша начинается с
    `prefix`; непоставленный параметр не ограничивает."""
    if owner and repo.rpartition('/')[0] != owner:
        return False
    if prefix and not repo.rpartition('/')[2].startswith(prefix):
        return False
    return True


def _user_get_by(account_id: str, env: dict) -> dict:
    """`{accountId, displayName}` человека по accountId (`rest/api/3/user`)."""
    user = jira_api_request('GET', 'rest/api/3/user', params={'accountId': account_id},
                            env=env) or {}
    return {'accountId': account_id, 'displayName': user.get('displayName') or account_id}


def _jira_main():
    parser = ToolArgumentParser(description='Jira Cloud: задача, поиск, комментарий.')
    parser.add_argument('--root', default='.', help='каталог проекта с .env.local')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_issue = sub.add_parser('issue', help='задача по ключу')
    p_issue.add_argument('key')
    p_issue.add_argument('--json', action='store_true', help='сырой JSON')
    p_issue_text = sub.add_parser('issue-text', help='задача читаемым текстом: шапка, описание, комментарии')
    p_issue_text.add_argument('key')
    p_search = sub.add_parser('search', help='задачи по JQL')
    p_search.add_argument('jql')
    p_search.add_argument('--limit', type=int, default=50)
    p_comment = sub.add_parser('comment', help='добавить комментарий (публикация!)')
    p_comment.add_argument('key')
    p_comment.add_argument('text', help="текст или '-' — из stdin")
    p_comment.add_argument('--attach', nargs='+', default=[],
                           help='файлы: приложить к задаче; строка `!имя!` в тексте вставит картинку, '
                                '`[^имя]` — ссылку на скачивание файла')
    p_edit = p_comment.add_mutually_exclusive_group()
    p_edit.add_argument('--edit', default='', help='id комментария: заменить его текст целиком, ничего не сохраняя')
    p_edit.add_argument('--append', default='',
                        help='id комментария: дописать абзацы в его конец, тело комментария остаётся как было')
    p_pushed = sub.add_parser('prod-pushed', help='комментарий «@QA I pushed to Prod» (публикация!)')
    p_pushed.add_argument('key', nargs='+', help='ключи всех задач этого релиза')
    p_pushed.add_argument('--mention', default='',
                          help='accountId, кого упомянуть там, где QA не нашёлся сам')
    p_pushed.add_argument('--dry', action='store_true',
                          help='показать, кого упомянет и что опубликует, не публикуя')
    sub.add_parser('myself', help='проверка доступа')
    p_download = sub.add_parser('download', help='скачать вложения задачи в каталог (права 600)')
    p_download.add_argument('key')
    p_download.add_argument('out_dir')
    p_download.add_argument('--name', nargs='+', default=[], help='подстроки имён файлов; пусто — все')
    p_branches = sub.add_parser('branches', help='ветки/PR панели «Development» задачи — по всем репозиториям')
    p_branches.add_argument('key')
    p_branches.add_argument('--owner', default='', help='владелец своих репозиториев, напр. BlackrockM')
    p_branches.add_argument('--prefix', default='', help='префикс имени своих репозиториев, напр. cashier-')
    p_branches.add_argument('--gaps', action='store_true',
                            help='только те, что дошли до dev/staging, но ещё не в master')
    p_move = sub.add_parser('move', help='перевести задачу в статус — соседний или через '
                                         'промежуточные (публикация!)')
    p_move.add_argument('key')
    p_move.add_argument('status')
    p_move.add_argument('--field', action='append', default=[], metavar='ИМЯ=ЗНАЧЕНИЕ',
                        help='поле экрана перехода по имени или id; ADF-текстовое оборачивается само')
    p_move.add_argument('--time-spent', default='', metavar='4h',
                        help='Time Spent — запись в worklog, там, где поле обязательное')
    args = parser.parse_args()

    env = jira_api_env(args.root)
    try:
        if args.cmd == 'issue':
            issue = jira_api_issue(args.key, env)
            print(json.dumps(issue, ensure_ascii=False, indent=2) if args.json
                  else jira_api_issue_text(issue, env['url']))
        elif args.cmd == 'issue-text':
            print(jira_api_issue_text(jira_api_issue(args.key, env), env['url']))
        elif args.cmd == 'search':
            for it in jira_api_search(args.jql, limit=args.limit, env=env):
                f = it['fields']
                print(f"{it['key']}\t{(f.get('status') or {}).get('name', '')}\t"
                      f"{(f.get('assignee') or {}).get('displayName', '—')}\t{f.get('summary', '')}")
        elif args.cmd == 'comment':
            text = sys.stdin.read() if args.text == '-' else args.text
            key = jira_api_key(args.key, env['aliases'])
            if args.append:
                # загрузка вложений, сборка абзацев и PUT — внутри jira_api_comment_append
                made = jira_api_comment_append(key, args.append, text, args.attach, env)
            else:
                if args.attach:
                    jira_api_attach(key, args.attach, env)
                media = jira_api_attachments_media(key, env) if (args.attach or args.edit) else {}
                made = (jira_api_comment_update(key, args.edit, text, env, media) if args.edit
                        else jira_api_comment(key, text, env, media))
            print(f"комментарий {made['id']}: {env['url']}/browse/{key}"
                  f"?focusedCommentId={made['id']}")
        elif args.cmd == 'prod-pushed':
            # сначала разбор всех ключей: без упоминания не публикуется, у одного ключа
            # без QA — не опубликован ни один, иначе повтор с --mention задвоит комменты
            planned, missing, fallback = [], [], None
            for k in args.key:
                qa = jira_api_issue_qa(k, env)
                if not qa and args.mention:
                    fallback = fallback or _user_get_by(args.mention, env)
                    qa = fallback
                if qa:
                    planned.append((k, qa))
                    print(f"{jira_api_key(k, env['aliases'])} · «@{qa['displayName']}{PROD_PUSHED_TEXT}»")
                else:
                    missing.append(jira_api_key(k, env['aliases']))
            if missing:
                sys.exit('jira: ' + ', '.join(missing) + ' — QA не найден, не опубликовано ничего; '
                                                        'перезапусти с --mention <accountId>')
            if not args.dry:
                for k, qa in planned:
                    made = jira_api_prod_pushed(k, mention=qa, env=env)
                    print(f"{made['key']} · комментарий {made['comment']['id']}: "
                          f"{env['url']}/browse/{made['key']}?focusedCommentId={made['comment']['id']}")
        elif args.cmd == 'download':
            for path in jira_api_download(args.key, args.out_dir, args.name, env):
                print(path)
        elif args.cmd == 'myself':
            me = jira_api_request('GET', 'rest/api/3/myself', env=env)
            print(f"{me['displayName']} · {me['emailAddress']} · {me['accountId']}")
        elif args.cmd == 'branches':
            rows = jira_api_issue_branches(args.key, env)
            if args.gaps:
                rows = jira_api_release_gaps(rows)
            print(jira_api_branches_table(rows, owner=args.owner, prefix=args.prefix))
        elif args.cmd == 'move':
            pairs = [f.split('=', 1) for f in args.field]
            if any(len(p) != 2 for p in pairs):
                sys.exit('jira: --field — в формате "Имя=значение"')
            fields = dict(pairs)
            update = {'worklog': [{'add': {'timeSpent': args.time_spent}}]} if args.time_spent else None
            key = jira_api_key(args.key, env['aliases'])
            if not jira_api_issue_move(key, args.status, env, fields or None, update):
                sys.exit(f'jira: {key} — в «{args.status}» не попасть: такого статуса нет в этом '
                         f'workflow или путь отрезан откатными; сейчас можно: '
                         f'{", ".join(jira_api_issue_transitions(key, env))}')
            print(f'{key} · переведено в «{args.status}»')
    except RuntimeError as err:
        sys.exit(f'jira: {err}')


if __name__ == '__main__':
    _jira_main()
