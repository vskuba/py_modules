# http_graphql_drift — дрейф GraphQL-операций из JS против схемы, офлайн

> Запросы e2e-репозитория живут в шаблонных строках JS, схема живёт на сервере.
> Сервер переименовывает `apm` → `paymentProviders`, меняет `DepositAmountRuleInput`
> на `PaymentProviderAmountRuleInput` — а прогон падает через неделю на первом
> `Cannot query field`. Инструмент сверяет текст запросов с SDL-файлом (или
> заранее скачанным JSON интроспекции) до всякого прогона и выдаёт `файл:строка`,
> путь от операции к полю и ближайшее имя из схемы. Сеть не трогает.

## 1. Вызовы

| Вызов | Для чего |
|-------|----------|
| `http_graphql_drift_schema_load(path)` | схема из файла (SDL `.graphql` или JSON интроспекции) → (`types`, `roots`) |
| `http_graphql_drift_collect(paths)` | из файлов и каталогов собрать (`операции`, `fragments`); JS через `http_graphql_script`, `.graphql` — как документ |
| `http_graphql_drift_check(operations, fragments, types, roots=None)` | сверка → список `GraphQLDriftProblem` |
| `http_graphql_drift_check_js(js_text, types, roots=None, file='')` | один JS-текст целиком; без шаблонов пробуется как голо GraphQL-документ |
| `http_graphql_schema_from_introspection(json)` | хелпер в `http_graphql_schema`: JSON интроспекции → SDL-текст, чтобы дальше жить SDL |

```python
types, roots = http_graphql_drift_schema_load('schema.graphql')
operations, fragments = http_graphql_drift_collect(['test_data/graphql'])
for problem in http_graphql_drift_check(operations, fragments, types, roots):
    print(problem.file, problem.line, problem.kind, problem.path, problem.suggestion)
```

CLI — `python -m http_.http_graphql_drift ИСТОЧНИК… --schema ФАЙЛ [--json] [--limit N]`;
человекочитаемый дайджест или список JSON, код возврата 1 — есть проблемы.
Каталоги обходятся рекурсивно, `node_modules`, `.git`, `dist`, `build`, `vendor`
и `*.min.js` пропускаются.

## 2. Что считается проблемой

| `kind` | про что |
|--------|---------|
| `поле` | поля нет в типе (или поле выбирают из скаляра/union) |
| `аргумент` | у поля нет такого аргумента |
| `тип` | тип (переменной, возврата, inline-условия) неизвестен схеме |
| `поле input` | в литерале `input:` поля нет в input-типе |
| `тип переменной` | тип переменной не проходит в аргумент (`Int!` против `String!`, null против `!`) |
| `переменная` | `$`-переменная используется, но в операции не объявлена |
| `фрагмент` | `...spread` на fragment, который нигде не объявлен |
| `разбор` | текст запроса не разобрался — отчёт не молчит, а говорит место |

`GraphQLDriftProblem`: `kind, file, line, operation, path, message, suggestion` —
`path` ведёт от имени операции через поля к месту (`createX.createX.apm`),
`suggestion` — ближайшее имя из схемы (`difflib`, регистронезависимо; чистое
укорочение имени отсекается, при переименовании это обычно другой тип).
Fragments проверяются по объявлению один раз, спреды — только на наличие,
поэтому циклы фрагментов отчёт не бесконечат.

## 3. Интерполяции

`${…}` в шаблонных строках заменяется токеном `_interp_N_` и во всех проверках
считается непрозрачным: поле, имя, тип или значение из интерполяции не проверяется
и не ругается. Проверяется всё вокруг него.

## 4. Ограничения

- Переменные, объявленные отдельными JS-объектами (`graphqlVariables.js`), не
  видны: сверяются только типы из сигнатуры самой операции.
- Принадлежность enum-значений и обязательность полей input-литерала не
  проверяются — только имена полей и совместимость типов переменных.
- Многострочная `${ … }` внутри запроса может сдвинуть нумерацию строк внутри
  этого запроса (число операций и файл не врут).
- `apm` → `payment_providers` подсказку не даст: имена далеко друг от друга,
  `difflib` честнее выдуманной подсказки — поле `suggestion` просто пустое.
- Кастомные имена корней берутся из блока `schema {…}` SDL или из
  `queryType`/`mutationType` интроспекции; без них — Query/Mutation/Subscription.

## 5. Тесты

`http_/http_graphql_document_test.py` — разбор текста; `http_graphql_script_test.py` —
выуживание из JS; `http_/http_graphql_drift_test.py` — сверка, регрессии на
настоящих «до»-запросах из истории e2e-репозитория (переименование поля `apm`
и input-типа `DepositAmountRuleInput`); `http_graphql_schema_test.py` — конвертер
интроспекции. Пусок: `PYTHONPATH=<репозиторий> pytest http_/ -q`.
