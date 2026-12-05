# Atlassian Cloud — Jira и Confluence из терминала

> Задача, JQL-поиск, комментарий, ветки задачи из панели «Development»
> (`jira_/jira_api.py`); страница, дерево, выгрузка пространства, CQL
> (`confluence_/confluence_api.py`). Один сайт, один токен, один запросчик —
> `jira_api_request(..., product=…)`.

## Ключи

`.env.local` проекта (или окружение процесса):

| Ключ | Что |
|---|---|
| `JIRA_URL` | `https://<сайт>.atlassian.net` — общий для Jira и Confluence |
| `JIRA_EMAIL`, `JIRA_API_TOKEN` | basic auth; токен — id.atlassian.com → Security → API tokens |
| `JIRA_KEY_ALIASES` | `TIER:TIER3,…` — префикс ключа в ветках → в Jira (знание проекта, в слое его нет) |
| `JIRA_FORWARD_STATUSES` | `Code Review,Developer Verification,…` — порядок «вперёд» для `move`, когда рёбра workflow не читаются |

## Команды

```bash
python -m jira_.jira_api issue TIER-1637
python -m jira_.jira_api issue-text TIER-1637        # шапка, описание, комментарии читаемым текстом
python -m jira_.jira_api branches TIER-1632 --owner BlackrockM --prefix cashier-
python -m jira_.jira_api branches TIER-1632 --gaps  # дошло до dev/staging, но ещё не в master
python -m jira_.jira_api search 'assignee = currentUser() AND statusCategory != Done'
python -m jira_.jira_api comment KEY-1 'текст'            # публикация — только по просьбе
python -m jira_.jira_api comment KEY-1 'Отчёт: [^report.pdf]' --append 256359 --attach report.pdf
#   дописать абзацы в конец комментария 256359, его тело (картинки, списки) не трогая;
#   `[^файл]` — ссылка на скачивание приложенного файла, `--edit ID` — наоборот,
#   заменить текст целиком (флаги взаимоисключающие)
python -m jira_.jira_api prod-pushed CAS-1 CAS-2         # «@QA I pushed to Prod» по задачам релиза (публикация!)
python -m jira_.jira_api prod-pushed CAS-1 --dry         # кого упомянет и что опубликует, не публикуя
python -m jira_.jira_api prod-pushed CAS-1 --mention ID  # кого упомянуть, если QA не нашёлся
python -m jira_.jira_api move CAS-1761 "Ready for QA" --field "Deployment plan=No" --field Migrations=No --time-spent 4h
#   перевод в статус — соседний или через промежуточные (публикация!)
python -m confluence_.confluence_api page <ссылка или id>
python -m confluence_.confluence_api tree CAS
python -m confluence_.confluence_api export CAS /tmp/cas  # <id>.md + index.tsv
python -m confluence_.confluence_api search 'space = CAS AND text ~ "payout"'
```

## Грабли

- ⚠⚠ **Scoped-токен на прямом адресе — `401 Client must be authenticated`**,
  будто неверен пароль. Работает только шлюз `api.atlassian.com/ex/<product>/<cloudId>`;
  `jira_api_request` уходит туда сам на 401. `scope does not match` — токен
  верен, не выданы scopes продукта.
- ⚠ Нет задачи и нет прав — **один и тот же 404**. Сначала ключ (`JIRA_KEY_ALIASES`).
- Jira-поиск — `POST rest/api/3/search/jql` (старый `/search` — 410), курсор `nextPageToken`.
- Тексты Jira — ADF (JSON-дерево), Confluence — storage XHTML с макросами `ac:`;
  оба модуля переводят в текст сами.
- **`comment --edit` переписывает комментарий целиком** — ADF строится с нуля, прежнее
  тело (картинки, списки) теряется. Дописать — `--append`: GET `…/comment/<id>`, к узлам
  дописываются абзацы, обратно PUT; с `--attach` файл крепится, а `[^файл]` в тексте —
  ссылка на его URL скачивания (`content` ответа attach), `!файл!` — картинка.
- Confluence: пространство в API — числовой id, не ключ; CQL только в v1 `rest/api/search`.
- **`prod-pushed` без упоминания не публикует**: QA — автор последнего перевода в
  «QA Verified» из `…/changelog`, у части записей смены статуса `author` нет — их
  пропускать, а не читать напрямую (ad-hoc скрипт падал KeyError'ом); иначе репортёр,
  если он не владелец токена. У одного ключа из релиза QA не нашёлся — не опубликован
  ни один, перезапуск с `--mention <accountId>`.
- **Ветки задачи (`branches`) —dev-status API, а не поля задачи**: id из
  `rest/api/3/issue/<key>?fields=summary`, дальше `rest/dev-status/latest/issue/summary`
  и `…/detail`. `applicationType` **не** «GitHub» — его берёт из summary
  (`pullrequest.byInstanceType`), у Cashier это `oAuth-com.github.integration.production`,
  а с plain «GitHub» панель пустая. Ветка могла дойти до dev/staging служебным PR'ом
  `<name>-dev`/`<name>-staging` — он считается той же веткой задачи (TIER3-1632);
  `--gaps` ищет то, что слили в dev/staging, но ещё не в master.
- **В нужный статус путь бывает не соседний** (CAS-1761: Task из In Progress в Ready
  for QA — только через Code Review → Developer Verification; Bug — прямо). `move`
  строит путь сам: рёбра из `workflow/search` (нужен Read workflow, без него — жадный
  ход вперёд по `JIRA_FORWARD_STATUSES`/категории статуса), откатные статусы (Backlog,
  Ready for Dev, Dev Paused, Reopened) не пересекает. Перед каждым POST обязательные
  поля перехода сверяются с `transitions?expand=transitions.fields` — не хватает,
  у вас `RuntimeError` со списком «Имя» (customfield_…), а не `400 Field … is
  required` от Jira; простая строка в ADF-текстовое поле оборачивается сама.
