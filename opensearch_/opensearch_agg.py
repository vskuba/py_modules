"""
Агрегации поверх opensearch_-сессии: terms-разбиения и date_histogram.

Точка входа общая, `python -m opensearch_.opensearch_ agg …`; здесь только
строитель тела запроса и расплющиватель бакетов. Транспорт, cookie-ротация и
смерть сессии — в `opensearch_.py`, не дублировать.

## Грабли (проверено на живом индексе приложений, OSD 3.9)

* **Поля — text с подполем `.keyword`** (`severity`, `jsonPayload.serviceName`, …).
  terms по голому text кластер отказывает: «Text fields are not optimised…» —
  прилетает как HTTP 400 через OSD и путается со сломанным запросом. Здесь это
  снимается само: при таком отказе запрос повторяется с `.keyword` на всех полях
  группировки. Поле даты (timestamp) трогать нельзя — `.keyword` у него нет.
* **Время — `timestamp`**, не `@timestamp` (см. docstring opensearch_).
* **terms отсекает по `--top`**: счётчик бакета — это внутри ветки, а не по
  окну целиком; «остальные» бакеты молча не попадают. Для полноты картины —
  параллельно `count`.
* **interval у date_histogram бывает двух видов**: словами (`hour`, `day`) —
  в `calendar_interval`, и с суффиксом (`6h`, `30m`) — в `fixed_interval`.
  Неверный ключ кластер ловит на парсинге (`failed to parse field
  [calendar_interval]`); здесь ключ выбирается по формату значения.
* **`--filter` по полю `.keyword` — точное равенство всей строки** (keyword
  индексируется одним термином, match_phrase по подстроке внутри него не ищется).
  Для подстрочного поиска — по обычному text-полю без `.keyword`.
* Ключи бакетов в rawResponse — служебные `_g0`, `_g1`, `_hist` (поля-ключи
  ломались бы на точках в имени поля); настоящие поля видит `opensearch_agg_rows`.
* **Пустой `agg` не молчит** (дефект 2026-12-05: молчаливый ноль стоил агенту
  четырёх бесполезных вызовов — «нет документов» и «сломанный запрос/поле»
  выглядят одинаково). `opensearch_agg_report` всегда называет причину пустоты:
  0 хитов — строка `# 0 документов по запросу (индекс …, окно …)`; хиты есть,
  бакетов нет — `# N документов, но поле <f> пустое — не то поле?`. `count` и
  `opensearch_timeline` печатают число всегда, тихим оставался только agg.
"""

from __future__ import annotations

import re

from opensearch_.opensearch_ import opensearch_filters, opensearch_search

KEYWORD_RETRY_MARK = "not optimised"
FIXED_INTERVAL_RE = re.compile(r"^\d+[smhdw]$")


def opensearch_agg_run(index: str, groups=(), hist: str | None = None, interval: str = "1h",
                       query: str = "all", filters=(), time_from: str | None = None,
                       time_to: str | None = None, time_field: str = "timestamp",
                       top: int = 20, env: dict | None = None, raw: bool = False) -> list | dict:
    """Выполняет terms-цепочку (вложенно, по top на уровень) и/или date_histogram.

    Возвращает строки [(doc_count, [путь...])]; `raw=True` — сырой rawResponse
    целиком. При отказе «Text fields are not optimised» повторяет с `.keyword`
    на полях группировки.
    """
    body = _agg_body(groups, hist, interval, query, filters, time_from, time_to, time_field, top)
    try:
        res = opensearch_search({"params": {"index": index, "body": body}}, env)
    except SystemExit as e:
        if KEYWORD_RETRY_MARK not in str(e):
            raise
        kw = [g if g.endswith(".keyword") else g + ".keyword" for g in groups]
        if kw == list(groups):
            raise
        body = _agg_body(kw, hist, interval, query, filters, time_from, time_to, time_field, top)
        res = opensearch_search({"params": {"index": index, "body": body}}, env)
    return res if raw else opensearch_agg_rows(res, groups, hist)


def opensearch_agg_rows(res: dict, groups=(), hist: str | None = None) -> list:
    """Расплющивает бакеты rawResponse в строки [(doc_count, [путь...])]."""
    rows: list = []
    top_key = "_hist" if hist else ("_g0" if groups else None)
    if top_key is None:
        return rows
    _walk(res["aggregations"][top_key]["buckets"], -1 if hist else 0, [], rows)
    return rows


def opensearch_agg_report(index: str, groups=(), hist: str | None = None, interval: str = "1h",
                          query: str = "all", filters=(), time_from: str | None = None,
                          time_to: str | None = None, time_field: str = "timestamp",
                          top: int = 20, env: dict | None = None) -> list:
    """Строки отчёта agg: бакеты `count\\tпуть…`, а пустой результат — с явной причиной.

    Пустота без объяснения нечитаема (пустой запрос? мёртвое поле? отказ кластера?),
    поэтому вместо бакетов печатается поясняющая `# `-строка:
    * 0 хитов — `0 документов по запросу (индекс …, окно …)`;
    * хиты есть, бакетов нет — `N документов, но поле <f> пустое — не то поле?`.
    """
    res = opensearch_agg_run(index, groups=groups, hist=hist, interval=interval,
                             query=query, filters=filters, time_from=time_from,
                             time_to=time_to, time_field=time_field, top=top, env=env,
                             raw=True)
    rows = opensearch_agg_rows(res, groups, hist)
    if rows:
        return ["\t".join([str(c)] + [str(x) for x in p]) for c, p in rows]
    return ["# " + _empty_note(_total(res), groups, hist, index, time_from, time_to)]


def _walk(buckets: list, depth: int, path: list, rows: list) -> None:
    for b in buckets:
        p = path + [b.get("key_as_string") or b.get("key", "?")]
        # OpenSearch кладёт вложенный agg прямо в бакет по имени; на других
        # кластерах тот же узел живёт под "aggregations" — берём где есть
        nxt = b.get("_g%d" % (depth + 1)) or b.get("aggregations", {}).get("_g%d" % (depth + 1))
        if nxt:
            _walk(nxt["buckets"], depth + 1, p, rows)
        else:
            rows.append((b["doc_count"], p))


def _agg_body(groups, hist, interval, query, filters, time_from, time_to, time_field, top) -> dict:
    body: dict = {"size": 0,
                  "query": {"bool": {"filter": opensearch_filters(query, filters,
                                                                  time_from, time_to, time_field)}}}
    aggs = _terms_chain(groups, top)
    if hist:
        key = "fixed_interval" if FIXED_INTERVAL_RE.match(interval) else "calendar_interval"
        hist_agg: dict = {"date_histogram": {"field": hist, key: interval,
                                            "min_doc_count": 1}}
        if aggs:
            hist_agg["aggs"] = {"_g0": aggs}
        body["aggs"] = {"_hist": hist_agg}
    elif aggs:
        body["aggs"] = {"_g0": aggs}
    return body


def _terms_chain(groups, top) -> dict | None:
    node = None
    for i in reversed(range(len(groups))):
        leaf: dict = {"terms": {"field": groups[i], "size": top}}
        if node is not None:
            leaf["aggs"] = {"_g%d" % (i + 1): node}
        node = leaf
    return node


def _total(res: dict) -> int:
    """Число хитов из rawResponse: dict {value} (OS 2+) либо голое число (старые)."""
    total = res.get("hits", {}).get("total", 0)
    return total.get("value", 0) if isinstance(total, dict) else int(total or 0)


def _empty_note(total: int, groups, hist, index: str,
                time_from: str | None, time_to: str | None) -> str:
    """Почему agg пуст: нет документов — или документы есть, а поле мёртвое."""
    if not total:
        win = f"{time_from or '…'}…{time_to or '…'}" if (time_from or time_to) else "не задано"
        return (f"0 документов по запросу (индекс {index}, окно {win}) — "
                "кластер запрос принял, совпадений нет; проверь запрос и поле")
    fields = list(groups) + ([hist] if hist else [])
    if len(fields) == 1:
        return f"{total} документов, но поле {fields[0]} пустое — не то поле?"
    return (f"{total} документов, но поля {', '.join(fields)} пустые — "
            "не те поля? (у text-полей terms идёт по .keyword — поле точно существует?)")
