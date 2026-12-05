"""
OpenSearch за Google SSO: запросы через Dashboards по SAML-сессии, без REST-кредов.

Модуль родился на выкладке (2026-11), где REST кластера оказался закрыт извне, а
вход — только SAML через Google. Карта ловушек — в docstring, она половина
ценности модуля.

## Конфиг — всё из своего `.env.local` (или из окружения процесса)

Общий слой не знает ни хостов, ни путей: проект задаёт их сам.

* `OPENSEARCH_URL` — адрес Dashboards; без дефолта, отсутствующий — внятный отказ.
* `OPENSEARCH_COOKIE` / `OPENSEARCH_COOKIE_SAML` — пара cookie сессии (Copy as cURL).
* `OPENSEARCH_STRATEGY` — id стратегии поиска; он у каждой установки свой, у
  известного деплоя это был `opensearch-with-long-numerals`.
* `OPENSEARCH_INDEX_FMT` — шаблон индекса для `opensearch_logwatch`
  (`myapp-{env}-fpm-*`).

По умолчанию конфиг читается из `.env.local` проекта (корень считает `config`);
файл в другом месте — `opensearch_env(env_file=…)` или `--env-file`.

## Карта ловушек (проверено на живой установке, OSD 3.9)

* **REST закрыт, `api/console/proxy` тоже (404).** Единственный живой путь к
  данным — `POST /internal/search/<стратегия>`. Стратегию угадать нельзя:
  типовой `opensearch-dashboards` отвечает «Search strategy not found» (500),
  а рабочий id задаётся настройкой проекта (`OPENSEARCH_STRATEGY`). Ошибку путают
  с отказом авторизации — это найденный эндпоинт, просто не та стратегия.
* **Нужны ОБА cookie**: `security_authentication` и `security_authentication_saml1`.
  С одним первым — 401 и принудительное затирание (`Set-Cookie …Max-Age=0`),
  что выглядит как «поддельный cookie», а на деле — нет второй половины сессии.
* **Ротация**: сервер выдаёт новый `security_authentication` в ответе, старое
  значение со временем умирает. Модуль подхватывает `Set-Cookie` и пишет
  обновление в env-файл — сессия живёт своей жизнью, руками не трогать.
* **`/api/authtypes`, `api/authtoken/keep_alive` — 404**: в этой версии OSD их
  нет, продлевать сессию нечем. Не искать.
* **401 вида `{"statusCode":401}` приходит от прокладки (Node/nginx), а не от
  кластера** — по формату тела отличай: ответ кластера содержит
  `error.type`/`status`.
* **Сессия умирает вместе с TTL SAML-асерции** (часы, не дни). Признак смерти:
  снова 401 на всё. Лечение: браузер → F12 → Network → любой
  `/internal/search/`-запрос → правой кнопкой → Copy as cURL → значения двух
  cookie в env-файл (файл модуль обновляет сам, см. выше — но только когда
  сессия ещё жива).

## Что здесь есть

* `opensearch_env` — конфиг доступа: `.env.local` проекта (резолвит `config`),
  явный `env_file`, а если файла нет — только `os.environ`.
* `opensearch_search` — POST в `/internal/search/...`, отдаёт `rawResponse`,
  по пути переписывает протировавшиеся cookie в env-файл.
* `opensearch_hits` — хиты одним списком (index/id/ts/_source), удобно в pipe.
* `opensearch_count` — только число попаданий.
* `opensearch_agg_run` (файл `opensearch_agg.py`) — terms-разбиения и
  date_histogram; `.keyword` к text-полям подставляется сам. `opensearch_agg_report`
  — те же строки для CLI: пустой результат назван (`0 документов по запросу…`),
  молчаливого нуля у agg больше нет.

CLI (паттерн индекса — свой, из настроек проекта):

    # 300 свежих логов по traceId (сортировка по времени вверх)
    python -m opensearch_.opensearch_ search 'myapp-prod-app-*' all \\
        --filter jsonPayload.traceId=4cba6a6a-... --sort timestamp --size 300

    # только счётчик
    python -m opensearch_.opensearch_ count 'myapp-prod-app-*' all \\
        --filter jsonPayload.traceId=4cba6a6a-...

    # разбивка: сервис x severity за окно (строки: счётчик, путь...)
    python -m opensearch_.opensearch_ agg 'myapp-prod-app-*' all \\
        --group jsonPayload.serviceName --group severity \\
        --time-from 2026-11-07T17:00:00Z --time-to 2026-11-09T17:00:00Z

    # лента по часам (полю timestamp — date, .keyword не трогает)
    python -m opensearch_.opensearch_ agg 'myapp-prod-app-*' all \\
        --hist timestamp --interval 1h --group severity

    # строка Lucene вместо JSON — уходит в query_string
    python -m opensearch_.opensearch_ count 'myapp-prod-app-*' \\
        'jsonPayload.message:*nack* AND NOT jsonPayload.logLevel:INFO'

    # свой JSON целиком (body _search)
    python -m opensearch_.opensearch_ search 'myapp-prod-app-*' '{"aggs": …}' --raw

⚠ ВНИМАНИЕ (PCI): в `jsonPayload.message` бывают чужие данные — маски, телефоны,
полные PAN. результаты держать в /tmp, в git/файлы репозитория не выгружать.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import ssl
import sys
import urllib.error
import urllib.request

from config.config import ENV_LOCAL_PATH
from tool_.tool_cli import ToolArgumentParser

# '' — `.env.local` проекта: корень считает config от себя (родитель чекаута
# py_modules), файла нет — только os.environ. Свой путь к env-файлу проект
# передаёт в opensearch_env(env_file=…) или --env-file; ротация cookie пишет туда.
DEFAULT_ENV_FILE = ""
DEFAULT_STRATEGY = os.environ.get("OPENSEARCH_STRATEGY", "")
UA = "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:159.0) Gecko/20100101 Firefox/159.0"


def opensearch_env(env_file: str = DEFAULT_ENV_FILE) -> dict:
    """Конфиг доступа: url, пара cookie, стратегия.

    Args:
        env_file: явный путь — как прежде: файл есть — значения из него (ротация
            cookie пишет обратно туда), файла нет — os.environ. Пусто (по
            умолчанию) — `.env.local` проекта через config, а если его нет —
            только os.environ.
    """
    if env_file:
        p = pathlib.Path(env_file)
        kv = {} if p.is_file() else dict(os.environ)
    else:
        p = pathlib.Path(ENV_LOCAL_PATH)
        kv = dict(os.environ)
    if p.is_file():
        for line in p.read_text().splitlines():
            m = re.match(r"^([A-Z_][A-Z0-9_]*)=(.*)$", line.strip())
            if m:
                kv[m.group(1)] = m.group(2)
    env = {
        "file": str(p),
        "url": (kv.get("OPENSEARCH_URL") or "").rstrip("/"),
        "strategy": kv.get("OPENSEARCH_STRATEGY", DEFAULT_STRATEGY),
        "cookies": {
            "security_authentication": kv.get("OPENSEARCH_COOKIE", ""),
            "security_authentication_saml1": kv.get("OPENSEARCH_COOKIE_SAML", ""),
        },
    }
    where = str(p) if p.is_file() else "окружении процесса"
    if not env["url"]:
        raise SystemExit(f"OPENSEARCH_URL пуст в {where}: укажи адрес кластера "
                         "Dashboards — общего хоста по умолчанию в слое нет")
    if not env["strategy"]:
        raise SystemExit(f"OPENSEARCH_STRATEGY пуст в {where}: id стратегии свой у каждой "
                         "установки (у известных — opensearch-with-long-numerals; типовой "
                         "opensearch-dashboards отвечает «Search strategy not found»)")
    if not env["cookies"]["security_authentication"]:
        raise SystemExit(f"OPENSEARCH_COOKIE пуст в {where}: сессия не заведена, "
                         "см. docstring модуля (Copy as cURL из браузера)")
    return env


def _persist_cookies(env: dict, fresh: dict) -> None:
    """Записать протировавшиеся cookie обратно в env-файл (файл 0600, секреты не в stdout)."""
    p = pathlib.Path(env["file"])
    if not p.is_file():
        return
    key_by_name = {"security_authentication": "OPENSEARCH_COOKIE",
                   "security_authentication_saml1": "OPENSEARCH_COOKIE_SAML"}
    text = p.read_text()
    changed = False
    for name, var in key_by_name.items():
        new = fresh.get(name)
        if new and new != env["cookies"].get(name):
            env["cookies"][name] = new
            text, n = re.subn(rf"^{var}=.*$", f"{var}={new}", text, count=1, flags=re.M)
            changed = changed or n > 0
    if changed:
        p.write_text(text)


def opensearch_search(body: dict, env: dict | None = None, timeout: int = 90) -> dict:
    """POST запроса в стратегию поиска; отдаёт rawResponse кластера.

    Тело — уже собранный `{"params": {"index": …, "body": {…}}}`. Cookie-ротация
    обрабатывается молча: свежее значение из ответа уходит в env-файл.
    """
    env = env or opensearch_env()
    url = f"{env['url']}/internal/search/{env['strategy']}"
    cookie = "; ".join(f"{k}={v}" for k, v in env["cookies"].items() if v)
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Cookie": cookie,
        "Content-Type": "application/json",
        "Accept": "*/*",
        "User-Agent": UA,
        "osd-xsrf": "osd-fetch",
        "osd-version": "3.9.0",
        "Origin": env["url"],
        "Referer": f"{env['url']}/app/data-explorer/discover",
    })
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
            set_cookies = resp.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        set_cookies = e.headers.get_all("Set-Cookie") or []
        body_txt = e.read().decode(errors="replace")[:400]
        _persist_cookies(env, _parse_set_cookie(set_cookies))
        raise SystemExit(f"HTTP {e.code} от OpenSearch Dashboards: {body_txt}"
                         + (" — сессия мертва, см. docstring (Copy as cURL)" if e.code == 401 else ""))
    _persist_cookies(env, _parse_set_cookie(set_cookies))
    doc = json.loads(raw)
    if "rawResponse" not in doc:
        raise SystemExit(f"неожиданный ответ (нет rawResponse): {json.dumps(doc)[:400]}")
    return doc["rawResponse"]


def _iso(ms):
    """epoch-миллисекунды из sort в ISO; не-число (нет сортировки) — как есть."""
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return ms
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat()


def _parse_set_cookie(headers: list) -> dict:
    fresh = {}
    for line in headers:
        m = re.match(r"^(security_authentication(?:_saml1)?)=([^;]*)", line)
        if m and m.group(2):
            fresh[m.group(1)] = m.group(2)
    return fresh


def opensearch_filters(query: str = "all", filters=(), time_from: str | None = None,
                       time_to: str | None = None, time_field: str = "timestamp") -> list:
    """Фильтры bool.filter: фрагмент запроса + match_phrase FIELD=VALUE + range по времени.

    `query` — `all`/`*`, JSON query clause либо строка Lucene
    (`jsonPayload.message:*nack* AND NOT jsonPayload.logLevel:INFO`), которая
    заворачивается в `query_string`. Строка, начатая с `{`, считается JSON —
    битый JSON падает с ошибкой, а не тихо уходит в Lucene.
    """
    parts: list = [_query_clause(query)]
    for f in filters or ():
        k, _, v = f.partition("=")
        parts.append({"match_phrase": {k: v}})
    if time_from or time_to:
        rng = {}
        if time_from:
            rng["gte"] = time_from
        if time_to:
            rng["lte"] = time_to
        parts.append({"range": {time_field: {**rng, "format": "strict_date_optional_time"}}})
    return parts


def _query_clause(query: str) -> dict:
    """all/* -> match_all; `{…}` -> JSON clause; остальное -> query_string (Lucene)."""
    text = query.strip()
    if text in ("all", "*", ""):
        return {"match_all": {}}
    if text.startswith("{"):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"query похож на JSON, но не разбирается: {exc}") from exc
    return {"query_string": {"query": text}}


def _build_body(index: str, query: str, args) -> dict:
    fs = opensearch_filters(query, args.filter, args.time_from, args.time_to, args.time_field)
    body: dict = {"query": {"bool": {"filter": fs}} if len(fs) > 1 else fs[0],
                  "size": args.size, "version": True}
    if args.sort:
        order = "desc" if args.sort.startswith("-") else "asc"
        body["sort"] = [{args.sort.lstrip("-"): {"order": order, "unmapped_type": "boolean"}}]
    if args.fields:
        body["_source"] = {"includes": args.fields.split(",")}
    return {"params": {"index": index, "body": body}}


def opensearch_count(index: str, query: str = "all", env: dict | None = None, **kw) -> int:
    """Число документов, подходящих под запрос."""
    ns = argparse.Namespace(filter=kw.get("filter"), sort=None, size=0,
                            fields=None, time_field=kw.get("time_field", "timestamp"),
                            time_from=kw.get("time_from"), time_to=kw.get("time_to"))
    r = opensearch_search(_build_body(index, query, ns), env)
    return r["hits"]["total"]["value"] if isinstance(r["hits"]["total"], dict) else r["hits"]["total"]


def opensearch_hits(index: str, query: str = "all", env: dict | None = None, **kw) -> list:
    """Хиты списком [{index,id,ts,_source}] — для pipes и агрегаций в памяти."""
    ns = argparse.Namespace(filter=kw.get("filter"), sort=kw.get("sort", "timestamp"),
                            size=kw.get("size", 100), fields=kw.get("fields"),
                            time_field=kw.get("time_field", "timestamp"),
                            time_from=kw.get("time_from"), time_to=kw.get("time_to"))
    r = opensearch_search(_build_body(index, query, ns), env)
    return [{"index": h["_index"], "id": h["_id"],
             # при --fields timestamp вылетает из _source — берём из sort (epoch ms)
             "ts": h["_source"].get("timestamp") or h["_source"].get("@timestamp")
                   or _iso((h.get("sort") or [None])[0]),
             "_source": h["_source"]} for h in r["hits"]["hits"]]


def _join_sort(argv: list) -> list:
    """argparse принимает `-timestamp` за флаг — склеиваем `--sort -x` в `--sort=-x`."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] == "--sort" and i + 1 < len(argv):
            out.append(f"--sort={argv[i + 1]}")
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def main() -> None:
    ap = ToolArgumentParser(prog="opensearch_", description=__doc__.splitlines()[1])
    ap.add_argument("--env-file", default=DEFAULT_ENV_FILE,
                    help="env-файл; по умолчанию .env.local проекта, файла нет — окружение процесса")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("index", help="паттерн индекса, напр. myapp-prod-app-*")
        sp.add_argument("query", help="all | JSON запроса (query_clause) | строка Lucene (query_string)")
        sp.add_argument("--filter", action="append", metavar="FIELD=VALUE",
                        help="match_phrase, повторяемый")
        sp.add_argument("--time-field", default="timestamp")
        sp.add_argument("--time-from", help="ISO, напр 2026-11-01T00:00:00Z")
        sp.add_argument("--time-to", help="ISO")

    sp = sub.add_parser("search")
    common(sp)
    sp.add_argument("--size", type=int, default=100)
    sp.add_argument("--sort", help="поле; -префикс = desc")
    sp.add_argument("--fields", help="csv list inclusion в _source")
    sp.add_argument("--raw", action="store_true", help="сырой rawResponse вместо NDJSON")
    spc = sub.add_parser("count")
    common(spc)

    spg = sub.add_parser("agg", help="terms-разбиения (.keyword сам) + date_histogram")
    common(spg)
    spg.add_argument("--group", action="append", default=[], metavar="FIELD",
                     help="terms-уровень, повторяемый; уровни вложенно")
    spg.add_argument("--hist", metavar="FIELD", help="date_histogram по полю даты (timestamp)")
    spg.add_argument("--interval", default="1h",
                     help="интервал: словами (hour/day) calendar или с суффиксом (6h/30m) fixed")
    spg.add_argument("--top", type=int, default=20, help="бакетов на уровень")
    spg.add_argument("--raw", action="store_true", help="сырой rawResponse вместо строк")

    args = ap.parse_args(_join_sort(sys.argv[1:]))
    env = opensearch_env(args.env_file)
    if args.cmd == "agg":
        if not (args.group or args.hist):
            ap.error("нужен хотя бы один --group или --hist")
        # импорт здесь: opensearch_agg зовёт этот модуль, наверху было бы кольцо
        from opensearch_.opensearch_agg import opensearch_agg_report, opensearch_agg_run
        if args.raw:
            print(json.dumps(opensearch_agg_run(args.index, groups=args.group, hist=args.hist,
                                                interval=args.interval, query=args.query,
                                                filters=args.filter, time_from=args.time_from,
                                                time_to=args.time_to, time_field=args.time_field,
                                                top=args.top, env=env, raw=True)))
        else:
            # report, а не rows: пустой agg обязан называть причину, а не молчать
            for line in opensearch_agg_report(args.index, groups=args.group, hist=args.hist,
                                             interval=args.interval, query=args.query,
                                             filters=args.filter, time_from=args.time_from,
                                             time_to=args.time_to, time_field=args.time_field,
                                             top=args.top, env=env):
                print(line)
        return
    if args.cmd == "count":
        print(opensearch_count(args.index, args.query, env, filter=args.filter,
                               time_field=args.time_field, time_from=args.time_from,
                               time_to=args.time_to))
        return
    if args.raw:
        ns = argparse.Namespace(filter=args.filter, sort=None, size=args.size,
                                fields=args.fields, time_field=args.time_field,
                                time_from=args.time_from, time_to=args.time_to)
        print(json.dumps(opensearch_search(_build_body(args.index, args.query, ns), env)))
        return
    for h in opensearch_hits(args.index, args.query, env, filter=args.filter,
                             sort=args.sort, size=args.size, fields=args.fields,
                             time_field=args.time_field, time_from=args.time_from,
                             time_to=args.time_to):
        print(json.dumps(h, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
