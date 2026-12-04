# Tool CLI — подсказка «did you mean» вместо сухих отказов argparse

> `invalid choice: 'issue_text' (choose from issue, issue-text, …)` и
> `unrecognized arguments: --slgu` — тупик для вызывающего: список choices глазами
> не сканируют, и команду перезапускают наугад. `ToolArgumentParser` — подкласс
> `argparse.ArgumentParser`, который на таких отказах дописывает `did you mean:
> <ближайшее>` по difflib, а однозначный вариант имени, где `_` стоит вместо `-`
> (и наоборот), принимает сам: `issue_text` прогоняется как `issue-text`.
> Инструмент — `py_modules/tool_/tool_cli.py`.

## 1. Как подключается

Одна замена класса у корневого парсера:

```python
from tool_.tool_cli import ToolArgumentParser     # py_modules на PYTHONPATH

parser = ToolArgumentParser(description='…')       # вместо argparse.ArgumentParser
sub = parser.add_subparsers(dest='cmd')            # дети наследуют подсказку сами
```

Ничего больше менять не нужно: разбор тех же аргументов идёт тем же argparse,
меняются только тексты отказов и молчаливое исправление `_`/`-`-варианта. Для чужих
проектов (cashier-service-ai и другие с `py_modules` submodule) — та же строка
импорта; если свой парсер собирается не в этом модуле, подставьте класс в нём.

## 2. Что именно чинится

| Отказ argparse | Что делает подкласс |
|---|---|
| `invalid choice: 'issue_text'` при единственном варианте `issue-text` | принимает молча, в stderr пометка `issue_text → issue-text` |
| `invalid choice: 'issue_textx'` | обычный отказ (код 2) + `did you mean: issue-text` |
| `unrecognized arguments: --jsonn` | подсказка по строкам опций, включая опции подкоманд |
| токен ни на что не похож (`x`) | никакой выдуманной подсказки — обычный отказ |
| вариант неоднозначен (`a-b_c` и `a_b-c` оба есть) | не принимает, перечисляет обоих в подсказке |

Ровно этот набор закрывает разбор отказов tool-запусков: опечатки `issue_text` vs
`issue-text`, `payment_gateway` vs `payment-gateway`, `job_log` vs `job-log`.

## 3. Грабли

⚠ Автопринятие трогает **только позицию подкоманды** (или позиционного `choices`) и
только когда вариант один: значения опций (`--root dev_box`) и пользовательские
позиционные значения — JQL, текст комментария, путь — не переписываются никогда.

⚠ Подсказка — диффлибсове близкое, а не «то, что вы хотели»: у мусорного токена
подсказки нет, и это правильно. Решение о перезапуске всё равно за вызывающим.

## 4. Где уже стоит

В py_modules класс стоит во всех CLI с subparsers и в circleci_ (у тех, что без
подкоманд, лечится хотя бы `unrecognized arguments` по флагам): `jira_/jira_api.py`,
`circleci_*`, `confluence_`, `browser_`, `pdf_`, `font_`, `video_`, `tiktok_`,
`whatsapp_`, `telegram_stars`, `docker_compose_ops`, `mysql_schema`, `web_fill`,
`opensearch_`, `image_manifest`, `text_grammar`, `translate_*`, `claude_session_switch`.
Новый CLI с подкомандами пишется сразу на нём.
