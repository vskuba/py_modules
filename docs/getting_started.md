# С чего начать — clacoto в своём проекте

> Общий слой подключается за минуту, а раскрывается за вечер. Здесь полный путь:
> подмодуль → поиск по своим модулям → свои инструменты → рецепты → журнал и
> хуки. Каждая команда в файле прогнана; подставьте свои имена там, где они
> написаны угловатыми скобками.

## 1. Подключение: submodule и одна команда

```bash
cd <ваш-проект>
git submodule add https://github.com/vskuba/clacoto .clacoto/core
.clacoto/core/tools/dev/project_/bin/cct_setup --claude-hooks
git add -A && git commit -m "Clacoto: инструменты агента"
```

Всё. `cct_setup` делает проект готовым сам, с голого каталога, где нет ни
`.clacoto/`, ни venv, ни настроек Claude Code:

- разворачивает `.clacoto/` (точку входа `bin/cct`, слой `core/`, `src/` с поисковым
  классом и примером инструмента с тестом, конфиги) — своё не трогает, созданное перечисляет;
- заводит `.venv` проекта и ставит в него `.clacoto/core/requirements-tools.txt`
  (`uv`, если он в PATH, иначе `python3 -m venv` + pip); `--no-venv` — только
  диагноз, без установки;
- дописывает хуки Claude Code в `.claude/settings.local.json` (команды — через
  `.venv/bin/python` проекта; чужие хуки и ключи остаются байт в байт) и выдаёт
  агенту право звать без спроса только чтение — `find` и `list`; запуск самих
  инструментов по-прежнему подтверждает человек: инструмент может тронуть базу;
- вписывает секцию «сначала поискать» в `CLAUDE.md`;
- печатает чеклист готовности: ✅ что есть, ❌ что починить (с командой починки),
  ➖ что необязательно. Выход без ❌ — ноль, идемпотентно: повторный запуск
  добавляет только недостающее и обновляет устаревшее.

Дальше — обычная работа: `cct find "<словами>"`, список
команд — `docs/project_tools.md`.

Коллеге, клонирующему проект, достаточно рекурсивного клона и той же команды —
хуки живут в незакоммиченном `.claude/settings.local.json`, их заводит setup:

```bash
git clone --recursive <репозиторий>
cd <репозиторий> && .clacoto/core/tools/dev/project_/bin/cct_setup --claude-hooks
```

(клон без `--recursive` чинится `git submodule update --init --recursive`).

Если слой в проекте уже есть, но лежит по-старому — как `clacoto/` или `py_modules/`
submodule в корне, — переезд одной командой: `cct migrate` покажет план,
`--apply` выполнит: `git mv` в `.clacoto/core`, `.gitmodules`, пути в текстах (включая
контейнерные `/app/clacoto`), снятие прежнего compat-симлинка; запущенные docker-контейнеры
со старыми `PYTHONPATH`/монтированиями инструмент назовёт отдельно — их стоит перезапустить.

Отключить слой назад — удалить его хуки из `.claude/settings.local.json` (setup
перед правкой оставляет `settings.local.json.bak-*` — можно вернуться к ней) и:

```bash
git submodule deinit -f .clacoto/core
git rm -f .clacoto/core && git rm -f .gitmodules
rm -rf .git/modules/.clacoto/core
```

Развернутый `.clacoto/` остаётся — он ваш, расслоение решает он сам;
поиск и большинство инструментов и после этого зовутся голым `python3`
(тяжёлые половины — `ai_vision`, `pdf_` — требуют своих зависимостей и
подключаются лениво, см. `docs/readme.md`, §Зависимости).

## 2. Поиск по своим модулям: `ToolFindProject` + `cct`

`tool_find` видит только тот корень, откуда запущен. Чтобы поиск знал и ваши
модули, в проекте заводится поисковый класс — наследник `ToolFindProject`
(`tools/dev/tool_/tool_find_project.py`) и точка входа `cct` — с общим именем во
всех проектах.

Всё это разом заводится одной командой: `.clacoto/core/tools/dev/project_/bin/cct_setup` разворачивает
`cct`, поисковый класс, пример инструмента с
тестом и конфиги, а следом печатает чеклист, что ещё осталось (ключи, хуки, реранкер);
идемпотентно, существующее не трогает. Устройство точки входа,
её команд и правила `.clacoto/tools/` — `docs/project_tools.md`; здесь — что внутри и как
править руками.

### 2.1 Класс

Файл `.clacoto/tools/clacoto_/clacoto_find.py` (путь фиксированный — диспетчер ищет класс там):

```python
"""Поиск инструментов проекта: общий слой clacoto + свои модули."""
from pathlib import Path

from project_.project_ import clacoto_tool_dirs
from tool_.tool_find_project import ToolFindProject, tool_find_project_main

ROOT = Path(__file__).resolve().parents[2]


class ClacotoFind(ToolFindProject):
    def roots(self):
        return clacoto_tool_dirs(ROOT)   # каталоги, чьи подкаталоги — namespace-ы

    # def local(self, query, limit):  — необязательно: то, что tool_find не индексирует
    #     ...                          (свои реестры, первая строка докстринга)


if __name__ == '__main__':
    tool_find_project_main(ClacotoFind)
```

Обязательный метод один — `roots()`: имя входа общее (`cct`), называть его
классу нечего. Ранжирование, склейка слоёв, откат без общего слоя, `--map` и разбор
аргументов — в базе.

### 2.2 Точка входа

Файл `cct` — один и тот же в каждом проекте, имя проекта в нём ни при чём
(оно в `CLACOTO_NAME`, §7):

```bash
#!/usr/bin/env bash
# Точка входа инструментов проекта: cct <модуль> [args…]
# Файл одинаков во всех проектах — имя проекта здесь ни при чём, оно в CLACOTO_NAME.
# Короткое имя ищется в .clacoto/tools/ (у немигрированных — в .clacoto/, project_ai/ или
# src/) как <имя>.py, затем <имя>_.py; дефис — то же, что подчёркивание.
# Полное `ns_.module` — как есть, тем же именем зовутся и модули Clacoto.
# `list` — все инструменты, `find "<что нужно>"` — поиск словами (свои первыми),
# `usage` — статистика запусков. Механика — Clacoto: tools/dev/project_/project_tools.py.
# Интерпретатор: CLACOTO_PYTHON, иначе .venv проекта, иначе python3.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${CLACOTO_PYTHON:-}"
if [ -z "$PY" ] && [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; fi
[ -n "$PY" ] || PY=python3
export PYTHONPATH="$ROOT/.clacoto:$ROOT/.clacoto/core${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m project_.project_tools --root "$ROOT" "$@"
```

`chmod +x cct`, и поиск живёт в проекте:

```bash
cct find "разовый запрос к базе"
cct find --map         # карта namespace-ов и тем
```

Строка запуска в находках печать берёт тоже отсюда: рядом с корнем ищется сперва
общее имя `cct`, потом — единственный запускаемый скрипт (или поисковый
класс назвал свою точку входа — для старых проектов), находка печатается как
`cct <модуль>`, иначе — `python3 -m <модуль>`.

## 3. Свои инструменты: `.clacoto/tools/<ns>_/`

Инструмент проекта — обычная модуль-функция в namespace-папке с CLI-разбором:

```python
# .clacoto/tools/<ваше>_/hello_.py
"""Сказать привет человеку; CLI: python3 -m <ваше>_.hello_ Вася."""
import sys


def hello_greet(name: str) -> str:
    """Сказать привет человеку по имени."""
    return f'Привет, {name}!'


if __name__ == '__main__':
    print(hello_greet(sys.argv[1] if len(sys.argv) > 1 else 'мир'))
```

Правила именования и разложения — `docs/code_rules.md`; докстринг публичной
функции — единственное, что читает поиск, поэтому «Сказать привет человеку по
имени» важнее, чем `hello_greet(hello: str) -> str`. Поиск найдёт её со своего
корня сама, без регистрации; в выдаче будет метка корня и строка запуска.

Полезно помечать модуль для поиска синонимами — строкой `Ищут словами: …` в
докстринге модуля (`docs/tool_find.md`, §«Ищут словами»).

## 4. Рецепты: сохранённые цепочки шагов

Рецепт — сохранённый ответ на вопрос «чем закрывают такую задачу», когда цепочка
нетривиальна (порядок, скрытый шаг, выбор контекста). Живут в личной папке
`.recipe/` вашего проекта, в git не попадают.

```bash
PYTHONPATH=".clacoto:.clacoto/core" python3 -m tool_.recipe.tool_recipe_save \
    --task 'поздороваться с клиентом и записать в журнал' \
    --step 'сказать привет=<ваше>_/hello_.py:hello_greet' \
    --why order --why-text 'запись обязана идти после приветствия'
```

Правила, которые стоит знать до первого сохранения:

- **Формат `--step`**: `текст шага=путь/до/модуля.py:имя_функции`. Путь —
  относительно корня поиска (каталога инструментов в префиксе не нужен: лишний путь каталога
  из ссылок срезается сам, остальные битые пути — отказ с внятной строкой, а не тихий
  «мёртвый» шаг).
- **`--why` обязателен**: `hidden_step`, `context_choice`, `order` или `split` +
  `--why-text` словами. Цепочку, которую поиск и так находит, хранение не улучшает.
- **`--force`** — сохранить, даже если сверка с поиском сказала «и так найдётся»;
  иначе такой случай — код возврата 1 без записи.

Показывается рецепт сам: `cct find` находит задачу — лучший рецепт
печатается над находками, мёртвые шаги помечаются, но не скрываются (`tools/dev/tool_/recipe/`).

## 5. Реранкер: перестановка кандидатов локальной моделью

Лексический поиск поверх порога похожести переставляет кандидатов реранкером —
standalone-сервисом llama.cpp. Что нужно:

```bash
pip install -r .clacoto/core/requirements-rerank.txt    # httpx + python-dotenv
```

Модель — `ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF` (скачать один раз), сервер:

```bash
llama-server -m qwen3-reranker-0.6b-q8_0.gguf --reranking --port 8080
```

Адрес — в `.env` проекта (`tools/system/config/config.py` грузит его сам):

```
LLM_RERANK_API_URL=http://127.0.0.1:8080/v1
```

Код дописывает к базе `/rerank`; пусто — реранкинг выключен, поиск лексический.
Проверка, что всё дошло:

```bash
PYTHONPATH=.clacoto/core python3 -c "from ai.ai_llm_rerank import ai_llm_rerank_enabled; print(ai_llm_rerank_enabled())"
# True — ключ прочитан, клиент жив (импорт зовёт httpx — запускать после установки выше);
# в выдаче поиска находки поверх порога помечены reranker-оценками.
```

⚠ Сервис слушает только на `127.0.0.1`. Когда реранкер недоступен, поиск не
ждёт таймаута каждый раз: на сетевую ошибку ставится маркер
`~/.cache/ai_llm_rerank/down-<хеш адреса>` и следующие 300 секунд (`AI_LLM_RERANK_DOWN_TTL`)
дополнение пропускается молча; успешный ответ снимает маркер.

## 6. Смысловой поиск: добор синонимов

Лексика не ловит «скинуть фотку», когда докстринг говорит «отправить
изображение». Добор кодирует запрос и опись моделью bge-m3 (int8, ONNX, CPU) и
добавляет находки, которых лексика не пустила. Что нужно:

```bash
pip install onnxruntime tokenizers     # модель в pip не входит
```

Модель — `gpahal/bge-m3-onnx-int8` (~560 МБ), скачивается один раз и берётся из
кэша huggingface (`~/.cache/huggingface/hub/models--gpahal--bge-m3-onnx-int8`):

```bash
hf download gpahal/bge-m3-onnx-int8   # или huggingface-cli download, как удобнее
```

Проверка — сама выдача поиска: пока добор не включился, первым делом в stderr
стоит строка `tool_find: смысловой добор пропущен: <причина>`; когда модель и
пакеты на месте, строки нет, а под находками появляется блок `по смыслу:`.

```bash
PYTHONPATH=.clacoto/core python3 -m tool_.tool_find "найти похожие картинки" 2>&1 | head -3
```

Клапан `TOOL_FIND_SEMANTIC=0` — выключить добор, не удаляя модель (полезно при
разборе «почему поиск стал странным»).

## 7. Конфигурация: `.env` и `.env.local`

Ключи слоя читаются через `config.config_get` (сверху — `.env`, поверх него
необязательный `.env.local` вашей машины; накладка побеждает всё). Файлы живут в
**корне проекта**, к которому clacoto подключён подмодулем:

```bash
# <ваш-проект>/.env.local
LLM_RERANK_API_URL=http://127.0.0.1:8080/v1
TOOL_FIND_ROOTS=<ваш-проект>/.clacoto/tools  # разделитель os.pathsep
```

Значения, которые стоит держать в `.env` (пустые — функция выключена или берёт
умолчание):

| Ключ | Что включает |
|------|--------------|
| `LLM_RERANK_API_URL` | реранкер поиска (§5); пусто — выключен |
| `LLM_RERANK_API_KEY` | bearer-заголовок, если реранкер закрыт |
| `TOOL_FIND_ROOTS` | дополнительные корни поиска, `os.pathsep` |
| `TOOL_FIND_SEMANTIC` | `0` — гасит смысловой добор (§6) |
| `TOOL_USAGE_OFF` | `1` — гасит журнал статистики (§8) |
| `CLACOTO_NAME` | имя проекта для журнала и подписей; пусто — имя каталога корня (§2, docs/project_tools.md §7) |

`CLACOTO_PYTHON` — не отсюда: его читает сам `cct` до запуска Python,
из окружения шелла, а не из `.env` (§2.2).

## 8. Журналы и статистика

Два журнала лежат в `~/.cache` и пишутся молча, ни одного сбоя наружу:

- `~/.cache/tool_usage/usage.jsonl` — запуски инструментов с кодами возврата
  (`tools/dev/tool_/tool_usage.py`; `TOOL_USAGE_OFF=1` выключает, `TOOL_USAGE_FILE` меняет путь).
- `~/.cache/claude_recipe_show/recipes.jsonl` — показы поиска; из него хук
  показывает человеку новые рецепты (§9).

Сводка — одна команда (по умолчанию по имени проекта из git):

```bash
PYTHONPATH=.clacoto/core python3 -m tool_.tool_usage --days 7
PYTHONPATH=.clacoto/core python3 -m tool_.tool_usage --days 0 --project <имя>
```

## 9. Хуки Claude Code: заставы и подсказки

Хуки слоя — обычный stdin/stdout JSON, живут в `harness/claude_/hook/`. Заводит их setup:

```bash
.clacoto/core/tools/dev/project_/bin/cct_setup --claude-hooks        # в .claude/settings.local.json проекта
.clacoto/core/tools/dev/project_/bin/cct_setup --claude-hooks=user   # либо глобально, в ~/.claude/settings.json
```

Команды пишутся абсолютными путями, интерпретатор — **python проекта
(`.venv/bin/python`)**, не «тот, что попался»: хук видит те же зависимости, что и
инструменты проекта. Повторный setup дублей не заводит и чужие хуки не трогает, а
интерпретатор в своих записях обновит, если venv переехал. Правки — JSON-мерж с
резервной копией `settings.local.json.bak-*`.

Вручную тоже можно — шаблон ниже (глобальный вешается в `~/.claude/settings.json`
и работает во всех проектах; `<дом>` — ваша домашняя, из неё виден clacoto
каждого проекта — если checkout-ов несколько, берите один, канонический). Здесь
интерпретатор — python с зависимостями слоя: ядру хуков хватает `python3`, но там,
где хук зовёт проектовые модули, надёжнее venv того проекта:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Write|Edit|MultiEdit|NotebookEdit",
        "hooks": [{"type": "command",
                   "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_dispatch.py pre-write"}]
      },
      {
        "matcher": "Bash",
        "hooks": [{"type": "command",
                   "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_dispatch.py pre-bash"}]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{"type": "command",
                   "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_dispatch.py post-bash"}]
      },
      {
        "matcher": "Write|Edit|MultiEdit",
        "hooks": [{"type": "command",
                   "command": "python3 .clacoto/core/harness/claude_/gate/claude_gate_code_review.py"}]
      }
    ],
    "UserPromptSubmit": [
      {
        "matcher": "",
        "hooks": [
          {"type": "command",
           "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_session_name.py"},
          {"type": "command",
           "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_session_goal.py"}]
      }
    ],
    "Stop": [
      {
        "matcher": "",
        "hooks": [{"type": "command",
                   "command": "python3 .clacoto/core/harness/claude_/hook/claude_hook_session_goal_stop.py"}]
      }
    ]
  }
}
```

Одна команда на событие — диспетчер: читает stdin одного вызова один раз и ведёт
проверки группы по порядку (первая находка — отмена, спотыль одной проверки не
глушит остальные). Группы: `pre-write` — сначала-поиск и «есть ли готовое»,
`pre-bash` — сначала-поиск и застава deploy, `post-bash` — подсказка рецептов и
журнал. Раздельные команды проверок работают по-прежнему, просто на каждый вызов
поднимают по интерпретатору и разбирают stdin заново; `setup --claude-hooks`
пишет диспетчером, попутно заменяя свои прежние раздельные записи.

- `claude_hook_dispatch.py` — он и есть: аргументом задаёт группу (`pre-write`,
  `pre-bash`, `post-bash`).

- `claude_gate_find_first.py` (`pre-write`, `pre-bash`) — перед правкой кода и перед
  командой агент обязан поискать готовое (`tool_find`/`cct find`/навык),
  иначе вызов отменяется одним показом подсказки. Клапан разового прохода:
  `CLAUDE_GATE_FIND_FIRST_PASS=1`.
- `claude_gate_tool_exists_check.py` (`pre-write`) — в записываемом коде ищет приметы
  ремесла (`tool_instead`: ssh, дампы, браузер…) и находит готовое — отмена с
  кандидатами; второй вызов по тому же файлу проходит.
  Клапан: `CLAUDE_GATE_TOOL_EXISTS_CHECK_PASS=1`.
- `claude_gate_deploy.py` (`pre-bash`) — выкладка: узнаёт команду выкладки по тексту и
  не пускает с находками «стоп». Клапан: `CLAUDE_GATE_DEPLOY_PASS=1`.
- `claude_gate_code_review.py` — партия из 3+ файлов кода: сверь затронутое с
  `code_rules.md` (правку не отменяет). Клапан: `CLAUDE_GATE_CODE_REVIEW_PASS=1`.
- `claude_hook_recipe_show.py` (`post-bash`) — показывает человеку рецепты, найденные
  поиском (из журнала §8, курсор по сессиям).
- `claude_hook_tool_usage.py` (`post-bash`) — запуски инструментов из команд агента —
  в журнал §8.
- `claude_hook_session_name.py` / `..._goal.py` / `..._goal_stop.py` — префиксы
  `t `/`g `/`l ` в сообщении: имя сессии и цели сессии (статусная строка).

Заставы — только те, что уместны без знания вашего проекта; остальные (разведка
фоновыми субагентами, приёмка вёрстки кадром) — факультативные группы плагинов,
включаются по вкусу: любой плагин, зависящий от clacoto, получает этаж в своём
`harness/` (точки расширения — `docs/claude_ext.md`).

**Проверка хука без Claude Code** — пустить хуке его stdin JSON руками
(ожидаемый результат — в комментарии):

```bash
# tool_usage: запуск модуля — строка в ~/.cache/tool_usage/usage.jsonl:
echo '{"session_id":"s1","cwd":"<ваш-проект>","tool_name":"Bash","tool_input":{"command":"PYTHONPATH=.clacoto/core python3 -m <ваше>_.hello_ Вася"}}' \
  | python3 .clacoto/core/harness/claude_/hook/claude_hook_tool_usage.py

# recipe_show: найти что-то той же сессией, потом позвать хуку — покажет «Поиск: …»:
CLAUDE_CODE_SESSION_ID=demo cct find "<что-нибудь>" >/dev/null
echo '{"session_id":"demo","cwd":"<ваш-проект>","tool_name":"Bash","tool_input":{"command":"cct find"}}' \
  | python3 .clacoto/core/harness/claude_/hook/claude_hook_recipe_show.py   # systemMessage с находкой

# find_first: транскрипт без следа поиска (свежей строкой!) и путь не из черновиков —
# отмена вызова, код 2; ⚠ пути /tmp/... и scratchpad/ застава черновиками считает:
NOW=$(date -u +%Y-%m-%dT%H:%M:%S.000Z)
echo '{"type":"assistant","timestamp":"'$NOW'","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"grep -rn db_ .clacoto"}}]}}' > /tmp/tr.jsonl
echo '{"session_id":"s2","cwd":"<ваш-проект>","tool_name":"Write","tool_input":{"file_path":"<ваш-проект>/new_mod.py","content":"x"},"transcript_path":"/tmp/tr.jsonl"}' \
  | python3 .clacoto/core/harness/claude_/gate/claude_gate_find_first.py; echo "exit=$?  # 2"

# tool_exists_check: код с приметой ремесла (здесь — ssh-скрипт) — кандидаты, код 2:
printf '%s' '{"session_id":"s3","cwd":"<ваш-проект>","tool_name":"Write","tool_input":{"file_path":"<ваш-проект>/remote_.py","content":"subprocess.run(\"ssh host bash -s\", shell=True)"}}' \
  | python3 .clacoto/core/harness/claude_/gate/claude_gate_tool_exists_check.py; echo "exit=$?  # 2"

# deploy: обычная команда — тихо, код 0 (застава оживает лишь на команде выкладки):
echo '{"session_id":"s4","cwd":"<ваш-проект>","tool_name":"Bash","tool_input":{"command":"ls -la"}}' \
  | python3 .clacoto/core/harness/claude_/gate/claude_gate_deploy.py; echo "exit=$?  # 0"
```

Свои пути и имена подставьте. Заставы помнят показанное (память — в
`~/.cache/claude_gate_*`): второй вызов по тому же файлу проходит.
Подробнее о договорённости хука (stdin, коды возврата, транскрипт) —
`docs/claude/hook/readme.md` и `claude_hook.md`.

## 10. CLAUDE.md проекта: «сначала поискать»

Короткий блок в `CLAUDE.md` проекта напоминает агенту о слое до первой строчки кода:

```markdown
## clacoto

Прежде чем писать функцию — искать готовое: `PYTHONPATH=.clacoto/core python3 -m
tool_.tool_find "<что нужно>"` (или `cct find`). Не нашлось — писать своё в
`.clacoto/tools/<ns>_/` с докстрингом, который поиск прочтёт. Правила слоя — `.clacoto/core/docs/`.
```

## 11. Частые грабли

- **`ImportError: No module named 'tool_'`** — нет `PYTHONPATH` (в проекте —
  `.clacoto/core`, со своими модулями — `.clacoto/tools`; у немигрированных работают и
  прежние каталоги, и прежние `clacoto`, `py_modules`); из checkout — запускать из его корня.
- **Поиск не видит мои модули** — не тот корень: `roots()` обязан указывать на
  каталог, чьи подкаталоги — namespace-ы (`.clacoto/tools`, у немигрированных — и прежние),
  а не на корень репозитория;
  заголовок «Корни поиска:» показывает, что реально прошло поиск.
- **Находки есть, а `cct` в строке запуска нет** — в `bin/` нет файла с
  общим именем: единственный скрипт зовётся сам, а если скриптов несколько и ни один
  не помечен как диспетчер (содержимое не ссылается на `tool_`/`-m`) — честное
  `python -m`; в старых проектах точку входа называли `entry()`.
- **Рецепты не показываются** — они личны (`.recipe/` в git не попадает и с
  другой машины их нет); ищутся по корням — пустые `--root`-ы сверки молча
  пропускаются.
- **Хук молчит** — проверьте путь в `settings.json` (он фиксирует checkout, из
  которого исполняется застава) и python в команде: у проектных хуков это
  `.venv/bin/python` проекта (перезапуск `setup --claude-hooks` обновит его, если
  venv переехал), у пользовательских — python с зависимостями слоя.
- **Реранкер молчит при живом сервере** — в `LLM_RERANK_API_URL` забыто `/v1`
  или сервер слушает не `127.0.0.1`; маркер дауна (§5) чинится ответом сервера
  или удалением файла из `~/.cache/ai_llm_rerank/`.
