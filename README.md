# Clacoto

**Clacoto — общий слой helper-библиотек и инструментов для разработки.** Сотни функций
по namespace-ам (`tool_`, `web_`, `mysql_`, `ai`, `adb_`…) и их поиск по намерению:
`cct find "отправить сообщение в telegram"` отвечает кандидатами — путь, описание,
готовая строка запуска. Поиск работает голым `python3`: без pip, без venv, без конфигурации.

## Установка плагина Claude Code — один раз на машину

```
/plugin marketplace add vskuba/clacoto
/plugin install clacoto@clacoto
```

Запустите `/clacoto:setup` — он проверит окружение и подключит инструменты этого
проекта. С первой сессии работают поиск `cct find` из любого каталога и заставы
«сначала поиск». Подробно — [`docs/plugin.md`](docs/plugin.md).

## Установка submodule — в каждый проект

```bash
cd <ваш-проект>
git submodule add https://github.com/vskuba/clacoto .clacoto/core
git commit -m "clacoto submodule"
git submodule update --init --recursive
```

Развернуть под ключ — `.clacoto/core/tools/dev/project_/bin/cct_setup`: заведёт
`.clacoto/` с точкой входа `cct`, зарегистрирует хуки Claude Code и покажет чеклист
остатка (`docs/project_tools.md`, §0). Слой живёт в `.clacoto/core/`, инструменты
проекта — в `.clacoto/tools/<тема>_/`: в корне проекта больше ничего, кроме `.clacoto/`.

Проверить, что живое (тот самый голый python3):

```bash
PYTHONPATH=.clacoto/core python3 -m tool_.tool_find "отправить сообщение в telegram"
```

Не нашлось — `cct find --map` покажет карту namespace-ов: что где лежит и какими
словами описано.

## Куда дальше

- [`docs/getting_started.md`](docs/getting_started.md) — полный путь: поиск по своим
  модулям (`ToolFindProject` + `cct`), свои инструменты рядом, рецепты, статистика,
  хуки Claude Code, реранкер и смысловой поиск.
- [`docs/plugin.md`](docs/plugin.md) — плагины: `clacoto` (этот слой) и механизм
   расширений для плагинов, зависящих от clacoto.
- [`docs/project_tools.md`](docs/project_tools.md) — механика точки входа `cct`:
  диспетчер `project_.project_tools`, `init`, layout `.clacoto/tools/<ns>_/`.
- [`docs/tool_find.md`](docs/tool_find.md) — как устроен сам поиск: корни, этажи, метки.
- [`presentation/`](presentation/) — слайды и пост о слое.
- [`docs/readme.md`](docs/readme.md) — оглавление всей документации.
- [`CLAUDE.md`](CLAUDE.md) — правила для тех, кто правит сам слой.

## Как устроен репозиторий

```
clacoto/
├── bin/cct            точка входа: cct find / list / <модуль> --help из шелла
├── clacoto_path.py    адрес раскладки: где корень слоя и как зовётся модуль с любого этажа
├── sitecustomize.py   режим (a): стоит корню слоя попасть в PYTHONPATH — этажи сами на пути
├── conftest.py        свои тесты стартуют из чистого шелла тем же механизмом
├── harness/claude_/   код Claude Code: хуки, заставы (hook/gate/), сессии, статистика
├── hooks/             hooks.json + sh-запускатель: хуки зовутся файлами, PYTHONPATH не нужен
├── skills/            навыки: /clacoto:setup, /code-map и остальные
├── scripts/ · config/ запускатель хуков и layout раскладки (.clacoto/{core,tools,report})
├── tools/             универсальные пакеты, разложены по шести темам:
│   ├── data/          базы и данные: mysql_, sql_, json_, journal_, redis_ …
│   ├── web/           веб: web_, browser_, page_, html_, uvicorn_ …
│   ├── media/         картинка, звук, видео: image_, pdf_, video_, translator_ …
│   ├── service/       обвязка сервисов: telegram_, github_, whatsapp_ …
│   ├── system/        среда: config, state, tmux_, docker_, adb_ …
│   └── dev/           разработка: tool_, project_, ai, commit_, tests_e2e …
├── docs/              документация: тема — файл, оглавление — docs/readme.md
└── .claude-plugin/    манифест плагина и маркетплейса
```

Импорты от раскладки не меняются: `from mysql_.mysql_query import …`,
`python -m tool_.tool_find` работают везде, где корень слоя попал на путь —
переменной `PYTHONPATH` (режим a), `sys.path.insert` в обвязке файла (режим b) или
`pythonpath` в pytest-ini с импортом `clacoto_path` в conftest (режим c). Этажи дописываются
после корня слоя, поэтому собственные пакеты проекта главные: `import config` в проекте
находит проект `config`, а не слой.

## Плагины-расширения слоя

Любой плагин Claude Code расширяет этот слой: если его манифест `.claude-plugin/plugin.json`
перечисляет зависимость от `clacoto`, каталог `harness/` установки становится этажом плагина —
точки расширения сессий (`claude_session_ext_*`) и хуков (`claude_hook_ext_*`) кладутся туда,
механизм описан в [`docs/claude_ext.md`](docs/claude_ext.md). Этаж кладётся на путь только
включённым плагином; адрес с этажа складывается и у выключенного. Пример такого плагина —
`clacoto-dsh` (субагентный харнес): свой репозиторий, свой маркетплейс, в этом репозитории
только строка-указатель.

## Для тех, кто правит слой

Правка здесь — правка всех проектов сразу: сигнатуры публичных функций не ломают,
знание о конкретном проекте сюда не попадает. Правила — `CLAUDE.md` и `docs/`;
сюита: `pytest -q -n 8` (в проекте — через `project_.project_worktree test`).
