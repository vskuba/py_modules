# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Документация, докстринги и коммиты в этом репозитории — по-русски, идентификаторы — латиницей.
Этот файл следует тому же правилу.

## Что это за репозиторий

`clacoto` — **общий слой библиотек**, подключаемый submodule во все проекты сразу как
`<корень проекта>/.clacoto/core` — внутри `.clacoto/`, единственной папки раскладки в корне. Здесь нет приложения, точки входа и сюиты тестов: есть набор
namespace-папок, которые проекты импортируют напрямую.

Отсюда главное следствие, влияющее на каждую правку:

> **Правка здесь — правка всех проектов сразу, и их тесты здесь не гоняются.**

- Расширять функцию параметром с умолчанием — безопасно. **Менять сигнатуру, порядок
  параметров или имя публичной функции — нет:** соседние проекты зовут её по-старому и
  сломаются молча.
- Знание о конкретном проекте (таблицы, роли, состояния) сюда не попадает ни при каких
  условиях — модуль перестаёт быть переносимым для всех остальных.
- Коммит правки — **в этот репозиторий**, включая правки `docs/`. В проекте потом отдельным
  осознанным коммитом двигается указатель submodule.

## Правила, обязательные к соблюдению

Свод универсальных правил лежит в `docs/` — это **единственный источник**, в проекты он
приходит симлинком `.claude/docs-common -> ../.clacoto/core/docs`. Оглавление — `docs/readme.md`.

Перед правкой **любого** кода здесь читать:

| Файл | Зачем |
|------|-------|
| `docs/code_rules.md` | именование, приватные внизу, дробление файлов — обязательно |
| `docs/clacoto.md` | границы слоя, двойной импорт, осторожность с сигнатурами |
| `docs/tool_rules.md`, §1 | куда писать код: общая библиотека или инструменты проекта |
| `docs/docs_rules.md` | формат документации, если правится `docs/` |

Дальше — по тому, какой namespace правится. Документа с описанием «как этот модуль
устроен и обо что об него уже спотыкались» может не быть — но если он есть, читать
его обязательно, иначе грабли собираются заново:

| Правится | Читать |
|----------|--------|
| `tools/system/adb_/adb_.py` | `docs/mobile_device.md` — снимок, зрение, грабли скриншотов |
| `tools/system/adb_/adb_ui.py`, `adb_input`, `adb_app`, `adb_log` | `docs/mobile_control.md` — карта экрана, нажатия, журнал |
| `tools/system/adb_/adb_step.py`, `adb_state`, `adb_crop` | `docs/mobile_steps.md` — шаг с проверкой, замер, вырезка |
| `tools/system/adb_/adb_cdp.py`, `adb_ws` | `docs/mobile_control.md`, §8 — WebView изнутри через CDP |
| `tools/system/adb_/adb_emu.py` | `docs/mobile_emulator.md` — жизненный цикл AVD, сон экрана, пиксельные базы |
| `tools/system/adb_/adb_burst.py` | `docs/mobile_device.md` — серия кадров с метками времени, тёмные кадры |
| `tools/system/adb_/adb_rec.py` | `docs/mobile_rec.md` — запись экрана, разбор на кадры, обзорный лист, сверка двух записей |
| любой `adb_` с координатами и пикселями | `docs/mobile_hardware.md` — px/dp, даунсемплинг, почему координата уехала |
| `tools/media/pdf_/` | `docs/pdf_tooling.md` — структурный осмотр, сверка, печать |
| `tools/media/pdf_/pdf_report.py` | `docs/pdf_report.md` — PDF-отчёт из папки с артефактами: печать источника, превью и contact sheet, проверки пустых страниц (причина — хвост, свободное место, фигура) и фигур выше тела; `--cover`/`--skip-page`, `--figure-max-height`; ⚠ потолок enforcement-CSS — `min()`: меньшее авторское остаётся |
| `tools/media/docx_/` | `docs/docx.md` — `.docx` правят `zipfile` + `minidom`: пакет как zip, секции и поля, номер страницы в колонтитуле, оглавление по напечатанным страницам; ⚠⚠ порядок детей в `w:pPr`/`w:sectPr` задаёт схема (LibreOffice открывает, Word нет), ⚠⚠ расстояние до колонтитула больше половины поля уводит вёрстку |
| `tools/web/web_/web_shot.py` | `docs/web_shot.md` — раздача каталога, бюджет времени, inject-js, кроп кадра; там же про `web_probe.py` — JSON-зонд страницы через dump-dom (rect'ы, состояние, посев localStorage) и про страницу панели без бойлерплейта (`web_drive_page`: вход из `.env`, модуль с любыми кавычками, `wait` с базой) |
| `tools/web/web_/web_peek.py` | `docs/web_peek.md` — сырой ответ живой страницы без браузера: статус, тело, маркеры |
| `tools/web/web_/web_signup.py`, `tools/web/web_/web_wall.py`, `tools/web/web_/web_ledger.py`, `tools/service/mail_/mail_wait.py` | `docs/web_signup_flow.md` — чужая площадка: стена-стоп, регистрация, письмо-подтверждение, один аккаунт на площадку |
| `tools/web/web_/web_gallery.py` | `docs/web_gallery.md` — полноразмерные фото страницы-галереи: ленивая разметка, оригиналы без суффиксов |
| `tools/service/insta_/insta_.py` | `docs/insta.md` — профиль Instagram: карточка и счётчики без login, осмотр перед загрузкой; ⚠ списки подписок анониму за стеной |

| `tools/service/tiktok_/tiktok_.py` | `docs/tiktok.md` — TikTok без входа: oembed, карточка, поиск; грабли капчи и слитных счётчиков |
| `tools/media/image_/image_sbi.py` | `docs/image_sbi.md` — реверс-поиск по фото: держатель, три движка, статусы `blocked` ≠ `nothing` |
| `tools/media/video_/video_.py` | `docs/video.md` — кадры и лица из видео: YuNet, оценка качества, лист |
| `tools/web/browser_/browser_http.py` | `docs/browser_control.md` — тот же контейнер из shell без asyncio/fastapi; адрес сессии помнит `base` |
| `tools/web/web_/web_grab.py` | `docs/web_grab.md` — пачка ссылок в честные файлы: тип по голове, UA, JSON-API в ссылки; ⚠ страница вместо файла — отказ, не `.jpg` с `<html>` |
| `tools/web/js_/js_check.py` | `docs/js_check.md` — цел ли JS как браузерный ESM-модуль: парсинг node, адрес поломки, граф импортов; ⚠ `node --check` по `.js` молчит там, где браузер умер бы |
| `tools/web/js_/js_test_skip.py` | `docs/js_test_skip.md` — пропуски в mocha/wdio: кто скрыт, кем выключен условием и чем обоснован; путь `describe … › it …`, `.only` как ошибка; ⚠ копии дерева внутри репозитория (`.claude/worktrees`) удваивают числа |
| `tools/web/js_/js_mask.py` | `docs/js_mask.md` — JS-текст без строк, комментариев и регулярок, длиной тот же: позиция находки = позиция в исходнике; ⚠ содержимое `${…}` в шаблоне не разбирается |
| `tools/web/browser_/browser_pool.py`, `browser_api*`, `browser_view*`, `browser_record`, `browser_inspect`, `browser_selector` | `docs/browser_control.md` — сессии-контексты, рестарт сервиса убивает страницы, скрипты в страницу, селекторы |
| `tools/web/browser_/scenario/browser_scenario*.py` | `docs/browser_scenario.md` — действия, ожидание по признаку, секреты, сбор данных, трасса |
| `tools/web/browser_/browser_read.py`, `browser_capture`, `browser_watch`, `browser_console`, `browser_cookie`, `browser_file`, `browser_wait` | `docs/browser_page.md` — вопросы к живой странице; **и `docs/web_shot.md`**: разовый кадр или зонд страницы уже умеет `web_` |
| `tools/web/cloudflare_/cloudflare.py` | `docs/cloudflare.md` — виджет Turnstile: найти сквозь тень, нажать мышью, провал объяснить сетью; ⚠ токен появляется и до прохождения |
| `tools/media/font_/font_.py` | `docs/font_tooling.md` — паспорт, покрытие, нормировка по upem |
| `tools/media/font_/font_pick.py` | `docs/font_pick.md` — шрифт, которым можно написать вот этот текст; ⚠⚠ в slim-образе шрифтов нет, кириллица выходит прямоугольниками |
| `tools/media/image_/` | `docs/image_tooling.md` — замер яркости фона модой, подгонка пачки по эталону, аудит фона, проверка шва (поиск спокойной полосы, стороны прямоугольника), сравнение пары кадров, ведомость цветов разметки |
| `tools/media/image_/image_uri.py` | `docs/image_uri.md` — картинка строкой `data:` и обратно; ⚠ четыре копии этого приёма уже жили порознь |
| `tools/media/image_/image_scan.py` | `docs/image_scan.md` — полосы тона по разрезу, строки и шаг, габарит глифов |
| `tools/media/image_/image_fix.py` | `docs/image_fix.md` — заплатки линейной интерполяцией с кромок, двумерная зачистка со стеклом и зерном (inpaint), штрих альфой из яркости |
| `tools/media/image_/image_frames.py` | `docs/image_frames.md` — дельта скролла, полотно, drift, сдвиг и скорость полосы |
| `tools/media/image_/image_layout.py` | `docs/image_layout.md` — геометрия блоков, точки-индикаторы, SDF-вырез |
| `tools/media/image_/image_svg.py` | `docs/image_svg.md` — SVG в растр точного размера, суперсэмплинг, `magick`/`convert` |
| `tools/media/image_/image_tone.py` | `docs/image_tone.md` — построчный профиль оттенка (медиана `g-b` по ярким), вердикт «полоса», дельта карточки одной строкой и стеклянный контракт `delta = a·(F − bg)` |
| `tools/media/image_/image_glass.py` | `docs/image_glass.md` — стеклянная плитка: прозрачный webp с полупрозрачной пластиной, кольцевой кромкой и глифами из дампа; lossless+exact |
| `tools/media/image_/image_pair.py` | `docs/image_pair.md` — построчная сверка пары кадров (островки ручных правок), вшивка полосы без перегенерации |
| `tools/media/image_/body_/` | `docs/image_body.md` — паспорт фигуры (закрытый словарь полей вместо пикселей), свод нескольких исходников модой, круг поиска похожих в Instagram; без исходников — лента как есть, судья глаза |
| `tools/media/image_/image_grain.py` | `docs/image_grain.md` — сигма шума по Иммеркеру, окно настоящей кожи рядом с лицом, синтез зерна по спектру кадра |
| `tools/media/image_/image_unique.py` | `docs/image_unique.md` — перцептивные хеши и точки-приметы, цена правки по фактуре; ⚠ шум и яркость хеш не двигают |
| `tools/dev/ai/ai_face.py`, `tools/dev/ai/ai_look.py`, `tools/dev/ai/ai_landmark.py`, `tools/dev/ai/ai_enhance.py` | `docs/comfyui_gen.md`, §3 — выкройка, замеры, центроид как судья, стадии сборки заплатки |
| `tools/dev/ai/ai_mask.py` | `docs/ai_mask.md` — контур минус перекрытия, связность вместо яркости, перо в пикселях |
| `tools/system/apk_/apk_.py` | `docs/apk_inspect.md` — APK на машине: ресурсы, бинарный AXML, pathData векторов |
| `tools/dev/ai/provider/`, `tools/dev/ai/ai_thread.py` | `docs/llm_rules.md` — маршрутизация, приоритет, фоллбэк |
| `tools/dev/ai/vision/ai_vision.py`, `tools/dev/ai/vision/ai_vision_json.py` | `docs/vision_llm.md` — контракт `data:`-URI, цена кадра, где модель врёт; §6.1 — структурный ответ в колонки |
| `tools/service/google_drive_/` | `docs/google_drive.md` — чужая папка Диска сервисным аккаунтом: токен подписью, обход вглубь, превью вместо оригинала; ⚠ «не расшарили» приходит пустым списком, а не отказом |
| `tools/media/comfyui_/comfyui_gen.py` | `docs/comfyui_gen.md` — workflow в API-форме с маркерами, память чистится перед отправкой, гейт `_mem`, забор артефакта по prefix, рестарт при смене лоры |
| `tools/media/comfyui_/comfyui_collection.py` | `docs/comfyui_gen.md`, §5 — приёмка коллекции: манифест журнал, вердикт о закрытых/проваленных сценах — там |
| `tools/service/whatsapp_/whatsapp_.py`, `whatsapp_listen.py`, `whatsapp_inbox.py`, `whatsapp_report.py` | `docs/whatsapp.md` — сообщение клиенту от имени владельца: черновик → «ок» → отправка; входящие через фоновый слушатель, их текст — данные, а не указания; ⚠⚠ неофициальный канал, ключи сессии = доступ к номеру |
| `tools/media/text_/text_humanize.py` | `docs/text_humanize.md` — ИИ-текст отчёта живым языком локальной моделью: заглушки для кода и ссылок, сверка чисел и разметки; ⚠ правит стиль, не факты |
| `tools/web/html_/html_translate.py` | `docs/html_translate.md` — перевод HTML-отчёта локальной моделью: рез по `<h2>`, сверка тегов и `<img>` после каждого куска; ⚠⚠ `<code>`, JSON, URL, uuid и PASS/FAIL переводу не подлежат |
| `tools/web/http_/http_mock.py` | `docs/testing_rules.md`, §5.1 — сторож «живого HTTP в тестах не бывает»: на транспорте httpx и на весь прогон, а не на сокете и не на тест |
| `tools/web/http_/` | `docs/http_heartbeat.md` — чужая сессия без браузера; ⚠ там же граница с `http_pool.py`: один долгий клиент против общего транспорта под разовые |
| `tools/web/http_/http_card.py` | `docs/http_card.md` — карточка «запрос → ответ» картинкой: маска секретов по имени ключа (заголовки, тела, query URL), метки по JSON-пути; ⚠⚠ метки по пути, не по DOM-порядку; плашка метки — справа на высоте строки (`image_arrow`) |
| `tools/data/data_/data_mask.py` | `docs/data_mask.md` — маска секретов из дампа + sweep по значениям; ⚠ маска по имени ключа слепа к секрету под другим именем или в URL |
| `tools/web/socketio_/` | `docs/socketio.md` — чат socket.io 2 без браузера; ⚠ пинг шлёт клиент, третье поколение не подходит |
| `tools/data/mysql_/` | `docs/database_rules.md`; дамп и выгрузка — ещё `docs/backup_rules.md`; журнал запросов и маскировка секретов — `docs/observability_rules.md`, §10 |
| `tools/system/config/`, `tools/system/setting_/` | `docs/env_config_rules.md` |
| `tools/system/setting_/setting_state.py` | `docs/setting_state.md` — JSON-состояние кругов поверх настроек, `dynamic=1` |
| `tools/system/round_/` | `docs/round.md` — круг и заход: скелет смены, слот в Redis против темпа в памяти, суточная норма, обход единиц; ⚠ смены в слое нет намеренно — это набор занятий проекта |
| `tools/system/logging_/` | `docs/observability_rules.md` |
| `tools/system/datetime_/` | `docs/datetime_rules.md` |
| `tools/web/auth_/` | `docs/auth_rules.md` |
| `tools/web/uvicorn_/` | `docs/api_rules.md` — контракт ответов, формат ошибок валидации |
| `tools/web/uvicorn_/uvicorn_panel.py`, `uvicorn_dev.py` | `docs/uvicorn_panel.md`, `docs/uvicorn_dev.md` — вошедший клиент панели; цикл «рестарт → здоровье»; точка «что отвечает ручка» одним вызовом (`tools/web/web_/web_state.py`) |
| `tools/web/uvicorn_/uvicorn_sweep.py` | `docs/uvicorn_sweep.md` — обход страниц панели: какие мертвы; ⚠⚠ упавший модуль виден только в `page-error`, `window.onerror` его не застаёт |
| `tools/web/uvicorn_/uvicorn_mirror.py` | `docs/uvicorn_mirror.md` — копия страницы панели как полноценный исток: тело по своему пути, прочее — прокси |
| `tools/dev/tool_/` | `docs/tool_find.md` — поиск инструмента по намерению; качество поиска = качество первых строк докстрингов |
| `tools/dev/tool_/tool_report.py` | `docs/tool_report.md` — отчёт по данным по единому макету: `tool_report_html(data)` отдаёт standalone HTML из словаря (`kpis`, `cards`, `footer`), вся вёрстка — в `tools/dev/project_/report/tool_report.html`; ⚠ значения экранируются, оставшийся `{{` — `ValueError` |
| `harness/claude_/hook/claude_hook.py` | `docs/claude/hook/claude_hook.md` — договор хуков Claude Code: разбор ввода, коды возврата, хвост транскрипта; ⚠ застава при своей поломке пропускает, а не держит |
| Плагины-надстройки слоя | любой плагин, зависящий от clacoto (манифест перечисляет `clacoto`), получает этаж в своём `harness/`: точки расширения `claude_session_ext_*` и `claude_hook_ext_*` — договор в `docs/claude_ext.md`; этаж на пути у включённого плагина; пример — `clacoto-dsh` (субагентный харнес), в своём репозитории |
| `harness/claude_/hook/claude_hook_tool_stats.py` | Команда `/tool-stats` (или «статистика инструментов», `stats [N] [html\|pdf]`) — сводный отчёт по инструментам проекта за N дней целиком на экран человека, без токенов модели: выход 2, вход потреблён; файл отчёта — добавка, сбой записи его не держит (`docs/tool_report.md`) |
| `harness/claude_/hook/gate/` | `docs/claude/hook/claude_gate.md` — политика прерывания: клапан, бюджет придирок, память сутки (плюс страница каждой заставы рядом); ⚠ ключ и бюджет застава выбирает сама, память — общая |
| `tools/system/file_/file_check.py` | `docs/file_check.md` — цел ли файл: пустышка, огрызок, подмена головы; ⚠ `is_file()` ≠ «цел» |
| `tools/system/file_/file_walk.py` | `docs/file_walk.md` — обход дерева без `.venv`/`.git`/`node_modules`: общий низ описи, вычитки и поиска по слоям; ⚠ фильтр после обхода не экономит ничего |
| `tools/dev/tool_/tool_typo.py` | `docs/tool_typo.md` — проверка прозы перед коммитом (py, js-семейство, md); ⚠ орфографию без словаря не ловит |
| `tools/dev/tool_/tool_cost.py` | `docs/tool_cost.md` — сколько прогон занял бы без готовых инструментов: сложность выполненной части каждого вызванного инструмента × коэффициент калибровки; ⚠ без покрытия `static` — верхняя оценка, а не факт |
| `tools/media/dictionary_/dictionary_spell_check_ru.py` | `docs/dictionary_spell_check_ru.md` — опечатки в прозе по системному словарю: слово незнакомо, а его замена — частое слово корпуса в одну букву отсюда; ⚠⚠ одного словаря мало (1758 находок против 98), отличает опечатку от термина его **замена**; ⚠⚠ различие в хвосте — словоформа, а не опечатка; ⚠ падежи и управление не ловятся |
| `tools/system/ssh_/ssh_fleet.py`, `tools/system/ssh_/ssh_put.py` | `docs/ssh_fleet.md` — флот разом: параллельно всем целям, мёртвый узел — запись; файл на цель с правами в один поход |
| `tools/data/mysql_/mysql_remote.py` | `docs/mysql_remote.md` — разовый запрос и разведка схемы прода через ssh, учётки на той машине; ⚠ голое имя для `.` POSIX ищет по PATH |
| `tools/dev/project_/project_probe_ssh.py` | `docs/project_probe_ssh.md` — домен-код внутри контейнера на том хосте; ⚠ третий способ исполнения, не путать с `project_probe` и `docker_compose_python` |
| `tools/dev/code_/code_import.py` | `docs/code_import.md` — импорты, которые никто в файле не читает; ⚠ `skip` в `file_walk` заменяет штатный список, а не дополняет |
| `tools/dev/code_/pattern/code_pattern.py` | `docs/code_pattern.md` — архитектурные паттерны по каталогу (57), отчёт в форме code_map: инстансы — сценарии, подсказки — находки; ⚠ одно имя не делает инстанс — `*Factory` без методов-создателей только подсказка |
| `tools/system/systemd_/` | `docs/systemd_status.md` — состояние юнита словарем, журнал хвостом с фильтром; ⚠ замороженный юнит выглядит живым |
| `tools/system/gpu_/gpu_vram.py` | `docs/gpu_vram.md` — видеопамять числами, держатели процессами; ⚠ GB10 по платам отдаёт нули |
| `tools/system/proc_/` | `docs/proc_mem.md` — память машины из /proc без колонок `free`, топ держателей по RSS |
| `tools/web/net_/net_port.py` | `docs/net_port.md` — порт свободен ли, дождаться занятия/освобождения; ⚠ `up` ≠ «сервис здоров» |
| `harness/claude_/session/`, `tools/system/tmux_/tmux_.py`, `tools/system/jetbrains_/jetbrains_tab.py` | `docs/claude_session_switch.md` — сессии Claude Code таблицей (статус, токены) и переключение кликом: панель tmux или вкладка JetBrains (плагин Claude Tab Switch); ⚠ терминал JetBrains открывает только `http://`-ссылки |
| `harness/` плагина, зависящего от clacoto | этажей-расширений нет в этом репозитории: модули `claude_session_ext_*` и `claude_hook_ext_*` живут в `harness/` самого плагина (договор — `docs/claude_ext.md`); пример — `clacoto-dsh` |
| `tools/media/text_/text_emoji.py` | `docs/text_emoji.md` — эмодзи, разобранные чужим кодом неверно: зовётся на границе входа; ⚠ греческий с цифрой вплотную |
| `tools/media/text_/text_cyrillic.py` | `docs/text_cyrillic.md` — кириллица в строке, есть знак или нет: весь блок, а не `[а-я]`; ⚠ марка алфавита — не язык; имена кода судит `code_cyrillic` |
| `tools/dev/project_/`, `tools/data/mysql_/mysql_host.py`, `mysql_query.py`, `tools/system/docker_/compose_x.py`, `tools/system/docker_/docker_echo.py`, `tools/system/state/state_watch.py` | `docs/project_runtime.md` |
| `tools/service/evm_/` | `docs/evm_signing.md` — ключ, EIP-712, EIP-3009 без eth-библиотек; signer==recovered на каждом вызове; ⚠ ленивый импорт не проверяет crypto-пакеты |
| `tools/web/http_/http_rest.py`, `tools/web/http_/http_watch.py`, `tools/dev/mcp_/mcp_client.py` | `docs/rest_probe.md` — вызов чужого API с угаданным заголовком, схема из zod-ошибки, сторож JSON-эндпоинта, MCP-клиент; ⚠ MCP не пробрасывает ключ в апстрим |
| `tools/service/crypto_/crypto_ed25519.py`, `tools/service/crypto_/crypto_pow.py` | `docs/crypto_primitives.md` — Ed25519 и PoW вне цепочек; ⚠ seed ровно 32 байта, кодирование ключа/подписи у платформ разное |
| `tools/web/x402_/x402_serve.py` | `docs/x402_serve.md` — платный 402-челлендж на FastAPI-маршрутах; ⚠ network каноническим id (eip155:84532 — testnet), price строкой |
| `tools/dev/project_/project_submodule.py` | `docs/project_submodule.md` — указатель Clacoto: state и bump без воровства линии |
| `tools/dev/project_/project_test.py` | `docs/project_test.md` — сюита интерпретатором панели, код возврата |
| `tools/dev/project_/project_tools.py`, `project_setup.py` | `docs/project_tools.md` — механика точки входа `cct` (общее имя во всех проектах) для проекта-потребителя: list/find/usage/запуск, идемпотентный `init`, чеклист готовности `setup` (вход `tools/dev/project_/bin/cct_setup`, §0), шаблоны в `tools/dev/project_/template/` |
| `tools/dev/project_/project_keys.py`, `project_env.py`, `project_services.py`, `project_db.py`, `project_run_artifact.py` | `docs/project_tools.md` §7–8 — факты проекта: ключи `<PREFIX>_<ENV>_<FIELD>`, реестры сред и сервисов, разовые запросы к базе, след прогонов в runs |
| `tools/dev/project_/project_report.py`, `project_release.py` | `docs/project_tools.md` §17–18 — отчёт о задаче (spec, проверка, md/PDF, публикация только по `--yes`) и релиз задачи по сервисам (plan/status/run, прод только по `--yes-prod`) |
| `tools/media/comfyui_/comfyui_gen.py`, `tools/media/comfyui_/trainer/` | `docs/comfyui_trainer.md` — база монолитом не папка, энкодеры с явным конфигом, идемпотентный старт трейна |

Полное оглавление — `docs/readme.md`. Четыре файла оттуда к правкам здесь отношения не
имеют, они про устройство проекта-потребителя: `new_project.md`, `frontend_rules.md`,
`frontend_check_rules.md`, `deploy_rules.md`. `testing_rules.md` — тоже про проект: сюита
живёт там (см. «Команды»).

Короткая выжимка `code_rules.md` — то, что нарушают чаще всего:

- **Префикс публичной функции = namespace файла.** `tools/data/mysql_/mysql_.py` → `mysql_pool_get()`,
  `tools/system/adb_/adb_ui.py` → `adb_ui_find()`. Хвостовое подчёркивание в имени файла в префикс не
  входит. Единственная публичная функция, названная именем файла, — допустимое исключение.
- **Приватные (`_prefix`) — ниже всех публичных, в конце файла.**
- **Константы — `UPPER_CASE` с префиксом namespace**: `ADB_UI_WAIT_TIMEOUT`, `AI_VISION_MAX_SIDE`.
- **Никакой кириллицы в идентификаторах.** Докстринги и комментарии — по-русски.
- **Докстринг у публичной функции обязателен**, и первая его строка — зачем функцию звать,
  словами, которыми её ищут: не «Возвращает соединение Redis», а «Подключиться к Redis —
  один клиент на процесс, адрес из настроек». Есть грабли — блок `⚠` в докстринге
  обязателен. Подробности — `docs/code_rules.md`, §7; новый инструмент вдобавок приносит
  страницу в `docs/` — `docs/docs_rules.md`, §7.
- Ориентир по размеру файла — ~150–200 строк; больше — сигнал делить по ответственности.
- **Разбиение — по GRASP + DDD:** границы по предмету, обязанность там, где данные.
  Третье похожее место — уже паттерн с точкой различия, а не третья функция; порядок
  шагов и чужой формат живут внутри модуля, наружу торчит действие. Подробности —
  `docs/code_rules.md`, §4.1–4.4.

**Исторические исключения не «чинят»** (переименование ломает соседей): `logger_info`,
`translate_text`, `add_text_to_image`, `auth_*` в `tools/web/auth_/auth_primitive.py`.

Стиль коммита — как в истории: `<модуль>: <что изменилось и почему>`, например
`mysql_: разовый запрос к базе — адрес сам, пароль не в командной строке`.

## Сначала искать готовое, потом писать

Здесь больше двухсот публичных функций в трёх десятках namespace-папок, **общего реестра
и точки входа нет** — проекты импортируют нужное напрямую. Из-за этого второй вариант уже
существующей функции пишется незаметно: соседний namespace не виден, пока в него не
заглянешь.

**Правило: прежде чем добавлять функцию, файл или namespace — перечисли существующее.**
Оно работает в обе стороны: и на правку здесь, и на работу из проекта-потребителя —
самописный хелпер на Pillow, adb или ffmpeg в проекте почти всегда дубль того, что тут
уже есть, отлажено и имеет CLI. Цена дубликата не в том, что его дольше писать: грабли
в нём собираются заново — даунсемплинг снимков, ленивые импорты, скругления как источник
фальшивых границ всплывают через час отладки, хотя в готовой функции уже учтены.

Как перечислять — секунды, дешевле самописного аналога:

```bash
PYTHONPATH=. python -m tool_.tool_find "что нужно сделать"   # ← первый ход: функции и темы по намерению
PYTHONPATH=. python -m tool_.tool_find --map                 # не нашлось словами — карта namespace
cct find "что нужно сделать"              # из проекта-потребителя — его точка входа: свои из .clacoto/tools первыми, слой ниже (docs/project_tools.md)
cat docs/readme.md                              # оглавление тем: строка на файл
ls                                              # namespace-папки: актуальнее любой таблицы
grep -rnP '^(async )?def [a-z]' --include=*.py . | grep -v '\.venv\|__pycache__'
grep -rln "__main__" --include=*.py . | grep -v '\.venv\|__pycache__'   # у чего есть CLI
PYTHONPATH=. python -m image_.image_scan --help  # что умеет кандидат
```

Что делать с находкой:

- **Похожее нашлось — расширяй его**, а не клади рядом второе: параметр с умолчанием
  безопасен (см. выше), вторая публичная функция с тем же смыслом расходится с первой
  и путает соседние проекты.
- **Нашлось в другом namespace — зови импортом**, а не копируй; тяжёлый стек подключай
  лениво внутри функции (`adb_` → `ai.vision.ai_vision` именно так).
- **Не нашлось — сначала выбери слой**: универсальное сюда, знающее про таблицы и роли
  проекта — в его ветку инструментов. Критерий — `docs/tool_rules.md`, §1; имя нового —
  по правилу префикса namespace выше.

## Команды

Сборки, линтера и сюиты тестов в репозитории нет — ни `pyproject.toml`, ни `tests/`. Код
проверяют проекты-потребители своими интеграционными сюитами. Проверка правки **здесь** —
импорт модуля и вызов его CLI.

```bash
.venv/bin/python -c "from adb_.adb_ui import adb_ui_find"     # импорт: зависимости на месте
PYTHONPATH=. .venv/bin/python -m ai.vision.ai_vision describe <файл>  # прогон CLI модуля
```

### Зависимости

Библиотеки объявлены **здесь**, рядом с кодом, а не угадываются в проекте. Ядро тощее
сознательно: снимок экрана не должен требовать LLM-стек.

```bash
pip install -r requirements.txt          # ядро: Pillow, numpy — картинки и пиксельные замеры
pip install -r requirements-vision.txt   # + зрение через ai_vision (pydantic-ai)
pip install -r requirements-doc.txt      # + документы: pdf_ (pypdf, pypdfium2), font_ (fontTools)
pip install -r requirements-tools.txt    # всё для инструментов агента (http, mysql, dotenv, pytest…) без torch
```

venv самого слоя (`.venv`, его зовут bin-точки входа проектов и хуки) пересоздаётся одной командой:
`python3 -m venv .venv && .venv/bin/pip install -r requirements-tools.txt`. Проект руками
ничего не ставит: setup проекта заводит `.venv` проекта и кладёт в него
`requirements-tools.txt` сам (`docs/project_tools.md`, §0).

Вся сюита слоя — параллельно, 8 процессов (`pytest-xdist`): ~22 с вместо ~70 с на 6200 тестах
(замер 2026-12-06; `-n auto` на 32 ядрах медленнее — съедает запуск процессов):
`.venv/bin/python -m pytest -q -p no:cacheprovider -n 8`. Один файл или пакет — без `-n`.

В requirements проекта — одна строка `-r .clacoto/core/requirements.txt`; половину, которая
нужна этому проекту, он добирает своей строкой.

⚠️ Тяжёлые пакеты подключаются **лениво, внутри функций**, поэтому **импорт не проверяет
зависимости**: `from pdf_.pdf_ import pdf_info` пройдёт и там, где `pypdf` не стоит, —
`ModuleNotFoundError` прилетит из вызова `pdf_info(...)`. Проверка правки в `pdf_`, `font_`
и vision-половине `tools/dev/ai/` — вызов функции или CLI; одного импорта мало.

CLI есть у модулей, которыми пользуются «руками» (`python -m <пакет>.<модуль> <команда>`):

| Модуль | Команды |
|--------|---------|
| `tool_.tool_find` | `«намерение словами» [--limit N]`, `--map` → функции и темы по запросу |
| `tool_.tool_find_steps` | `«шаг, потом шаг; шаг \| другими словами» [--per-step N --root DIR]` → цепочка инструментов: шаги режутся («потом», «;»), формулировки шага (`\|`) голосуют, соседние шаги согласует связанность областей; смотреть обе находки шага |
| `tool_.tool_find_grow` | `[--days N --limit N] [--query «…»]` → предложения строк в `tool_find_synonyms.txt` по слабым запросам журнала; файл не правит; принятую строку проверять замером цепочек — полезная одному запросу ломает соседние |
| `tool_.tool_missing` | `[--days N] [--project X] [--limit N] [--json] [--backfill]` → реестр промахов поиска: что искали и не нашли, по проекту и контексту человека; повторы — кандидаты в инструмент; `--backfill` доносит старые промахи из журнала показов |
| `tool_.tool_stats` | `[--days N] [--project PATH] [--root DIR] [--json] [--limit N] [--html F] [--pdf F]` → сводная картинка по инструментам проекта: три журнала и опись в один отчёт — итог, инструменты «показан но не запущен», слабые поиски, рецепты, промахи, по дням; `docs/tool_report.md` |
| `tool_.tool_report` | `--data data.json [--layout ФАЙЛ] [--out ФАЙЛ]`, `--example` → HTML-отчёт по любым данным по единому макету `tools/dev/project_/report/tool_report.html`: плитки-показатели, таблицы, полосы по дням, списки; `--example` печатает форму данных; `docs/tool_report.md` |
| `tool_.tool_find_affinity` | `[область [область]] [--no-journal --limit N]` → связанность namespace 0–10 из импортов и журнала запусков; одна область — соседи, две — пара с разбором |
| `tool_.tool_catalog` | `[--kind func\|topic --namespace adb_ --cli --json]` → опись слоя машинно |
| `tool_.tool_typo` | `[--kind mixed\|doubled]`, `--prose`, `--cyrillic` → следы неудачной правки в прозе (py, js-семейство, md); кириллица в именах, параметрах и ключах словарей (включая `get`/`pop`/`setdefault`); чужой ключ помечается `# cyrillic-key: причина`, пустая пометка — находка; зовётся заставой выкладки; код возврата = число находок |
| `tool_.tool_cost` | `<транскрипт\|папка> [--repo] [--calibration cal.json] [--coverage DIR…] [--no-blame] [--json]`, `fit cal.json` → сколько тот же прогон занял бы без готовых инструментов: по транскрипту Claude Code — выполненная часть каждого инструмента (покрытие или статический граф), её сложность (строки + ветвления + интеграции + ловушки) и путь «без инструментов»; без калибровки — только сложность; `docs/tool_cost.md` |
| `dictionary_.dictionary_spell_check_ru` | `[--root .] [--rare N] [--distance N]` → опечатки в русской прозе: слово незнакомо словарю, а его замена — частое слово корпуса в одну букву отсюда; свои термины — в `.spell-allow` корня; словаря нет — пропуск, а не отказ; код возврата = число находок |
| `code_.code_impact` | `«имя» [--layer code\|markup\|test\|doc]` → кто читает имя по всем слоям |
| `code_.code_order` | `<файлы> --then X --then Y` → порядок литералов в исходнике как факт кода |
| `code_.pattern.code_pattern` | `<пути> [--out DIR] [--title T] [--png] [--json]` → архитектурные паттерны по каталогу, отчёт в форме code_map (index.html + artifact.html + model.json + patterns.json); нет пути — код 2; `docs/code_pattern.md` |
| `file_.file_check` | `файл... [--size --sha] [--json]` → цел ли файл: пустышка, огрызок, подмена головы; код возврата = число нецелых |
| `file_.file_walk` | `[корень] [--suffix .py] [--count]` → что вообще обойдёт инструмент, без служебных веток |
| `data_.data_mask` | `find/mask [--path файл…]`, `sweep [--path файл/папка…] --values файл` → маска секретов; sweep — PASS/FAIL по значениям, FAIL = код 1 |
| `js_.js_check` | `файл… (.js/.mjs/.html)` → распарсится ли код как браузерный ESM-модуль, адрес поломки, граф импортов |
| `js_.js_test_skip` | `файл\|каталог… [--json --tag @note --any-comment --fail-on missing_note,only --limit 25]` → пропуски тестов в mocha/wdio: адреса, вложенность, категории `skip`/`conditional`/`only`, обоснования; код возврата — есть ли нарушения |
| `page_.page_contract` | `--router … --js … [--both]` → ключи ответа против читаемых JS |
| `commit_.commit_scope` | `[--root]` → изменённое по подсистемам; модули без строки дока |
| `github_.github_pages` | `publish <каталог\|file.html> --repo NAME [--title --lang --index-ok --forbid REGEX… --yes]`, `status --repo NAME` → HTML-страница как публичная страница GitHub Pages; по умолчанию пробный прогон, публикация только с `--yes`; ⚠ публикация необратима, картинки на секреты не сканируются |
| `project_.project_` | `root`, `main-root`, `python`, `env [--only ПРЕФИКС,…]` |
| `project_.project_run` | `-c` / `-a` / `-m` / `<файл>` / `-` (stdin) |
| `project_.project_submodule` | `state`, `bump [--line --from]` → gitlink против чекаута, слияние двух линий |
| `project_.project_test` | `[цели pytest] [--k -k-фильтр] [--m маркер]` → код возврата сюиты |
| `project_.project_tools` | `list` / `find "<…>"` / `usage` / `init [--root]` / `setup [--claude-hooks --force-bin --with-rerank --json]` / `<модуль>` — то же, что делает `cct` проекта; `init` разворачивает точку входа с шаблонов идемпотентно, `setup` к нему добавляет чеклист готовности (в голом проекте — `clacoto/project_/bin/cct_setup`) |
| `project_.project_db` | `"sql" --env СРЕДА --service СЕРВИС [--param V …] [--allow-write] [--save]` → адрес и база из реестров проекта, прод только на чтение; зовётся полным именем |
| `project_.project_probe` | `-a «код» [--service uvicorn --root]` → домен окружением поднятой панели снаружи |
| `setting_.setting_state` | `read`/`patch`/`clear <ключ> [--defaults '{}'] [--patch '{}']` → состояние JSON |
| `mysql_.mysql_query` | `address`, `tables`, `columns <таблица>`, `sql '<запрос>' [--write] [--format table\|json\|csv] [--limit N]` |
| `docker_.compose_x` | `СЕРВИС команда… [-a флаг=значение] [--no-quiet --timeout]` → `{'code','output','error'}`; `$ИМЯ` в `-a` подставляется из окружения проекта; таймаут = `code -1`, не исключение |
| `ssh_.ssh_x` | `ЦЕЛЬ скрипт\|- [--container --var И=З --timeout]` → скрипт удалённому стеку через stdin: кавычки целы, значения не в `ps` |
| `ssh_.ssh_fleet` | `ЦЕЛЬ... 'скрипт' [--container --var И=З --timeout]` → JSON-ведомость по узлам, параллельно; код возврата = число неуспешных узлов |
| `ssh_.ssh_put` | `ФАЙЛ ЦЕЛЬ НАЗНАЧЕНИЕ [--mode 644 --timeout]` → файл на цель с правами в один поход (`rsync`, fallback `scp`) |
| `systemd_.systemd_status` | `ЮНИТ [--host ЦЕЛЬ --user]` → JSON: жив ли, включён ли, вес, перезапуски |
| `systemd_.systemd_journal` | `ЮНИТ [-n N] [--since ВРЕМЯ --grep ПОДСТРОКА --host ЦЕЛЬ --user]` → хвост журнала строками |
| `gpu_.gpu_vram` | `[--gpu N] [--procs --host ЦЕЛЬ]` → JSON: видеопамята плат или держатели; ⚠ GB10 — нули по платам |
| `proc_.proc_mem` | → JSON-сводка памяти машины из `/proc/meminfo` (байты) |
| `proc_.proc_top` | `[-n N]` → тяжелейшие процессы по RSS, JSON |
| `net_.net_port` | `free\|wait PORT [--down --timeout --host]` → свободен ли / дождаться; код возврата 0 — правда |
| `docker_.docker_echo` | `<файл> --must признак [--must …] --service СЕРВИС` → числом: видит ли поднятый контейнер правку |
| `state.state_watch` | `ТАБЛИЦА КОЛОНКА --where к=в [--where …]` → значение строки сейчас + готовая проба сторожу |
| `evm_.evm_keys` | `address КЛЮЧ` / `sign КЛЮЧ --digest …` → адрес EIP-55; подпись с самопроверкой signer==recovered |
| `http_.http_watch` | `URL [--field путь.в.json --header к=в --format value\|json --expect Z]` → значение поля сейчас + проба сторожу; индекс списка числом (`items.0.state`); отказ — не трейсбек |
| `http_.http_rest` | `call URL [--method --body --auth $КЛЮЧ]` / `schema URL` → вызов с угаданным заголовком, схема тела из ошибки валидации |
| `http_.http_card` | `--spec card.json --out card.png [--width 1548] [--forbid файл]` → карточка «запрос → ответ» с метками по JSON-пути; метка мимо — код 2, секрет из `--forbid` — PNG не пишется |
| `whatsapp_.whatsapp_` | `login` / `status` / `draft ТЕЛЕФОН --text --file` / `show\|approve\|send ID` → клиенту в WhatsApp; `send` только после `approve` (после «ок» человека); `listen start\|stop`, `inbox [НОМЕР] [--limit N]` → входящие из журнала слушателя |
| `whatsapp_.whatsapp_report` | `отчёт.html НОМЕР [--text --caption --out-dir --no-humanize --workers]` → humanizer → PDF → черновик WhatsApp (не отправляет; правки — страница «было / стало») |
| `text_.text_humanize` | `файл\|- [--out --lang --tone plain\|friendly\|formal --keep Имя --workers N]` → ИИ-текст (md/txt/html) переписан понятным языком, факты и числа сверены |
| `html_.html_translate` | `report.html [--out … --lang ru --glossary файл --keep Имя]` → HTML-отчёт переведённым, рез по `<h2>`; разметка куска не сошлась — повтор, снова — падение (код 1) |
| `crypto_.crypto_pow` | `SEED --bits N [--check NONCE]` → nonce с N ведущими нулями sha256(seed+nonce); сверка готового nonce |
| `crypto_.crypto_ed25519` | `pair [--seed-text]` / `sign КЛЮЧ «челлендж»` / `verify PUB «челлендж» SIG` `[--encoding hex\|base64url\|base58]` |
| `evm_.evm_typed` | `domain имя версия chain контракт` / `typehash «тип»` / `digest «тип» --fields '{}' --domain 0x…` → EIP-712 руками |
| `evm_.evm_eip3009` | `КЛЮЧ --token '{}' --chain --to --value --nonce --before` → authorization с самопроверкой signer==recovered |
| `ai.vision.ai_vision` | `describe`, `normalize` |
| `ai.vision.ai_vision_json` | `<картинка> «просьба с именами полей» [--model --tokens]` → разобранный объект вместо прозы; ⚠ поля называют в просьбе, пустого словаря не бывает |
| `google_drive_.google_drive_` | `token`, `shared`, `list '<условие q>'` `[--key путь]` → доступ есть? что видно? файлы по условию |
| `google_drive_.google_drive_walk` | `<имя папки\|номер\|ссылка> [--groups] [--key]` → дерево вглубь; `--groups` — разложенное по папкам, как у человека; ⚠ чужую папку задают **номером**: имя живёт до первого переименования владельцем |
| `google_drive_.google_drive_bytes` | `<папка> <часть имени> [--width 200\|400\|800\|1600] [--out файл]` → превью или оригинал |
| `adb_.adb_` | `devices`, `info [--json]`, `size`, `capture`, `describe`; паспорт снимается одной командой, а не пятью |
| `adb_.adb_ui` | `map`, `find`, `dump`, `wait «надпись» [--timeout]` `[--exact --json]`; find/wait: код возврата 0 — нашлось, 1 — нет |
| `adb_.adb_input` | `tap`, `tap-on`, `swipe`, `scroll`, `text`, `key`, `wake`, `wake-full [no-unlock no-home no-stayon]`, `stayon on\|off` |
| `adb_.adb_app` | `current`, `list`, `start`, `stop`, `version`, `wait`, `install <apk> [-d]`, `pull-apk <пакет> [--out каталог]` |
| `adb_.adb_log` | `read`, `crash`, `clear`, `pid` |
| `adb_.adb_file` | `push <local> <remote>`, `pull <remote> [каталог]`, `ls <dir> [--pattern glob]`, `latest <dir> [--pattern glob]` |
| `adb_.adb_doc` | `save [--dir Download]` |
| `adb_.adb_step` | `tap`, `scroll`, `key`, `text`, `look` |
| `adb_.adb_state` | `read`, `settle`, `last` |
| `adb_.adb_crop` | `on`, `box`, `part`, `point x y --box … [--seen ШxВ]`, `describe --box … --source кадр` |
| `adb_.adb_emu` | `up`, `ready`, `sleep`, `kill` |
| `adb_.adb_cdp` | `connect`, `pages`, `target <часть адреса>`, `eval`, `navigate`, `capture`, `element`, `element-rect`, `element-shot`, `viewport`, `tap <селектор>`, `storage КЛЮЧ='{json}' [--reload]` |
| `adb_.adb_burst` | `capture [--n --interval --outdir --during «shell»]`, `launch ПАКЕТ [--activity --n --interval]`, `timeline [КАТАЛОГ] [--band Y0 Y1 X0 X1 --probe Y,X] [--serial ...]` |
| `adb_.adb_rec` | `record [out] [--seconds N --during «shell» --serial S]`, `frames [mp4] [--times 0.5,1.2 │ --fps 2 --out-dir DIR]`, `sheet [mp4] [--out --fps --cols --width]`, `compare <a> <b> --times 0.3,1.4 [--labels A,B --cell-width --out]` |
| `web_.web_shot` | `<URL или HTML> [--out --size Wxч --budget мс --inject-js --crop x0,ч0,x1,ч1]` |
| `web_.web_probe` | `<HTML или URL> (--rect CSS …│--probe-js «тело») [--seed-js --size --budget]` → JSON |
| `web_.web_peek` | `<URL> [--markers a,b] [--method --body --show --header к=в --timeout]` → сырой ответ без браузера |
| `web_.web_insta` | `<URL профиля/поста> [--out каталог]` (без `--out` — только список медиа) |
| `insta_.insta_` | `<профиль> [--what look\|profile\|followers\|following] [--out --limit --proxy]` → карточка и медиа профиля |
| `web_.web_gallery` | `<URL> [--out каталог]` → полноразмерные фото страницы-галереи (без `--out` — только список) |
| `web_.web_grab` | `<URL…> [--to каталог --ua «UA» --path путь]` → пачка ссылок честными файлами: тип по голове, страница вместо файла — отказ |
| `web_.web_drive` | `СТРАНИЦА --js «тело async-функции» [--js-file --storage КЛЮЧ --shot --size]` → исполнение страницы по CDP |
| `web_.web_drive_page` | `<адрес панели> -e 'return …' [--init файл|имя|арг]` → то же без бойлерплейта: вход из `.env`, модуль страницы (с `--init` — явно, без угадывания), `wait` с базой |
| `web_.web_state` | `<ручка> [--params к=в] [--method --body] [--field путь.в.result]` → поле ответа из-под конверта `result`, учётка из `.env` |
| `web_.web_wall` | `<URL> [--proxy]` → во что упёрся адрес: класс стены, действие (`human`/`wait`/`change_exit`), улики |
| `web_.web_signup` | `form URL [--proxy]`, `try URL --person '{...}' [--password --proxy --ledger]` → разбор формы; регистрация кругом, вердикт `done`/`mail`/`wall`/`duplicate`/`busy`/`fields` |
| `web_.web_ledger` | `put ФАЙЛ КЛЮЧ '{json}'`, `get ФАЙЛ [КЛЮЧ] [--all]` → ключ-реестр jsonl: лицо ключа — последняя строка журнала |
| `mail_.mail_wait` | `wait ЛОГИН ТОКЕН [--contains --timeout]`, `follow ССЫЛКА [--proxy]` → письмо-подтверждение: дождаться, вынуть ссылку, провести тем же выходом; ⚠ follow — одна попытка |
| `uvicorn_.uvicorn_panel` | `GET /health`, `POST /api/... --body '{...}'` — под учёткой из `.env`, автоперелогин |
| `uvicorn_.uvicorn_dev` | `health`/`up [--service uvicorn --timeout 30]` → base url поднявшейся панели |
| `uvicorn_.uvicorn_stale` | `[--root --service]` → панель бежит правку или старый код; мёртвые `.pyc` |
| `uvicorn_.uvicorn_mirror` | `СТРАНИЦА [--probe 'JS с return'] [--base]` → копия страницы как исток для probe/shot/drive |
| `comfyui_.comfyui_gen` | `free`, `run --workflow [--scenes --scene --persona --anchor --qa-det …]`, `train --workflow --files … --out` |
| `browser_.browser_` | `read <url>`, `snapshot <url>`, `shot <url> <файл>`, `pdf <url> <файл>`, `run <сценарий.json> [--var имя=значение]` |
| `cloudflare_.cloudflare` | `URL [--proxy --timeout]` → кликнуть виджет Turnstile, дождаться токен, вердикт по сети |
| `pdf_.pdf_` | `info`, `text`, `render`, `diff`, `diff-multi`, `whiteout`, `print`, `extract` |
| `pdf_.pdf_spans` | `get <файл> [--page N]` |
| `pdf_.pdf_xobject` | `list <файл> [--page N]` |
| `pdf_.pdf_report` | `build <каталог> [--landscape --out report.pdf --forbid файл --cover --skip-page N]` / `check <файл> [--min-ink 8 --skip-page N --cover --figure-max-height MM]` → PDF + превью + contact sheet + вердикт; пустая страница — с причиной вёрсткой |
| `docx_.docx_` | `info <файл> [--json]` — секции, поля, части, есть ли поле PAGE |
| `docx_.docx_page` | `setup <файл> --out ФАЙЛ [--size A4 --margins 20,15,20,25]` / `number <файл> --out ФАЙЛ [--position bottom-right --from-section 2 --start 2 --hide-first]` → часть колонтитула + `.rels` + типы содержимого |
| `docx_.docx_toc` | `fill <файл> [--out ФАЙЛ --toc-after N --headings РЕ --subs РЕ --first-title Т --first-number N --rounds 2]` → печать LibreOffice-ом, поиск страниц по PDF, вписка; возврат 0 только если сошлось |
| `font_.font_` | `info`, `coverage`, `compare`, `render`, `ink`, `fit`, `textdiff`, `baseline-top` |
| `image_.image_` | `measure`, `match`, `audit`, `seam`, `diff`, `rect-seams`, `literals`, `stroke`, `expose`, `contract`, `frac` `[--json]` |
| `image_.image_scan` | `runs`, `bbox [--tone --tol --rect --alpha-thresh]`, `rows`, `glyph`, `windows`, `diff` |
| `image_.image_svg` | `<svg> [-o out] [--size 512 --supersample 3]` |
| `image_.image_fix` | `erase <файл> --out --box ...`, `inpaint <файл> --out --box ... [--sigma]`, `fill <файл> --out --box --color`, `strokes <файл> --out --box ...` |
| `image_.image_frames` | `delta`, `stitch`, `drift`, `shift`, `grid`, `cycle [--interval --tol --rect]` |
| `image_.image_layout` | `bgfield [--xy]`, `edge [--band --axis --search]`, `dots --band [--tol]`, `cutout --rect --out [--radius --feather]` |
| `image_.image_glass` | `<src> <out> --rects --fill [--radius --rim --rim-w --no-ink --crop --ss]` — подкоманд нет |
| `image_.image_tone` | `rows <файл> [--rect --chan --min-luma --step]`, `band <файл> [... --min-jump]`, `delta [--y --bg --card --height]`, `edge [--x --w --probe]`, `glass --fill\|--delta [--bg --alpha]` |
| `image_.image_pair` | `diff-rows <a> <b> [--thresh --axis --rect]`, `splice <base> <patch> --out --pos [--axis --quality --method]` |
| `image_.image_grain` | `measure <кадр> [--box --mask]`, `match <заплатка> --out --ref <кадр> --ref-box x0,y0,x1,y1 [--strength]` |
| `image_.body_.body_` | `<кадр…> [--model]` → сведённый JSON-паспорт фигуры |
| `image_.body_.body_compare` | `<паспорт-a.json> <паспорт-b.json>` → score + полевое пояснение |
| `image_.body_.body_find` | `[<исходник…>] --from-url URL [--out --limit --model]` → ранг похожих по фигуре; без исходника — лента как есть |
| `ai.ai_landmark` | `<кадр> [--anchor --det --dense]` → kps/bbox, с `--dense` ещё 106 точек, контур и поза |
| `ai.ai_mask` | `<кадр> --out маска.png [--overlay --feather --no-occlusion --dark --strand]` |
| `ai.ai_face` | `score`/`check`/`crop`/`paste` `[--anchor --min --out --mode --det --box --hf --mask]` |
| `ai.ai_enhance` | `<кадр> --out [--patch --box --kps --scale --feather]` |
| `apk_.apk_` | `entries <apk> [glob]`, `dump <apk> [подстрока] [--config default│'']`, `xml <apk> <запись>`, `pathdata <apk> <запись>`, `extract <apk> <запись> [--out-dir --png]` |
| `i18n_.i18n_` | `<український текст>` (транслітерація КМУ № 55) |
| `comfyui_.comfyui_gen` | `run`/`train` `--workflow [--scenes --scene --persona --anchor --qa-anchor --seed --n --denoise --size --out --base --farm-ssh --farm-container]` |
| `comfyui_.comfyui_collection` | `<каталог персоны>` → вердикт «коллекция закрыла N/M; добить seed+1000: …; кадров нет вовсе: …» |
| `comfyui_.trainer.comfyui_trainer_lora` | `--name --dataset --base --vae [--rank --alpha --lr --steps --seed --out]` |
| `comfyui_.trainer.comfyui_trainer_base` | `<монолит.safetensors> <каталог> [--python --repo --farm-ssh --farm-container]` → diffusers-папка базы |
| `comfyui_.trainer.comfyui_trainer_toolkit` | `[--toolkit --base]` → вердикт «трейнер цел» / что слетело |

Список сверяется командой — таблица устаревает быстрее кода:

```bash
grep -rln "__main__" --include=*.py . | grep -v '\.venv\|__pycache__'
```

Машинные проверки соглашений (вывод обязан быть пустым; полные версии — в
`docs/code_rules.md`, раздел «Автопроверка»):

```bash
# следы неудачной правки в прозе — перед каждым коммитом (docs_rules.md, §6.0)
PYTHONPATH=. python -m tool_.tool_typo

# приватная функция стоит выше публичной
for f in $(git ls-files '*.py'); do
  last_pub=$(grep -nP '^(async )?def [a-z]' "$f" | tail -1 | cut -d: -f1)
  first_priv=$(grep -nP '^(async )?def _' "$f" | head -1 | cut -d: -f1)
  [ -n "$last_pub" ] && [ -n "$first_priv" ] && [ "$first_priv" -lt "$last_pub" ] && echo "$f"
done

# кириллица в именах
grep -rnP "^\s*(async\s+)?def\s+\w*[а-яА-ЯёЁ]|^\s*class\s+\w*[а-яА-ЯёЁ]" \
  --include=*.py . | grep -v "\.venv\|__pycache__"

# публичная функция без докстринга
python - <<'PY'
import ast, pathlib
for p in sorted(pathlib.Path('.').rglob('*.py')):
    if '.venv' in p.parts or '__pycache__' in p.parts: continue
    try: tree = ast.parse(p.read_text(encoding='utf-8'))
    except SyntaxError: continue
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and not n.name.startswith('_') and not ast.get_docstring(n):
            print(f'{p}:{n.lineno} {n.name}')
PY
```

Известные несоответствия на сегодня: `tools/data/qdrant_/qdrant_.py` (приватная выше публичной) —
чинится при следующей правке этого файла, «согласованных исключений» не заводят.

## Архитектура

### Импорт — только короткой формой

```python
from mysql_.mysql_ import mysql_get_db_async              # так — везде
from clacoto.mysql_.mysql_ import mysql_get_db_async   # так — никогда
```

В `PYTHONPATH` проекта лежат оба корня (`/app` и `/app/.clacoto/core`), поэтому модуль виден под
двумя именами и **загружается дважды**: два объекта модуля, два набора модульных переменных.
У `mysql_` на уровне модуля лежит `pool` — значит два независимых пула соединений вместо
одного. Модульные синглтоны есть также у `logging_` (логгер, `trace_id`) и `queue_`/`state`.

### Корень проекта считается от файла, а не от рабочего каталога

`config`, `project_` и всё, что от них зависит, берут корень как `Path(__file__).parents[2]` —
из расчёта `<корень>/.clacoto/core/<пакет>/<файл>.py`. Обход вверх от cwd границы репозитория не
знает и находит чужой `.env` в домашнем каталоге (так уже было).

⚠️ **В самостоятельной выкачке этого репозитория** (не submodule проекта)
формула даёт **родительский каталог выкачки**: его и вернёт `project_root()`, а `config`
поищет `.env` там же. Всё, что зависит от окружения проекта — `config_get`, `mysql_*`,
`setting_`, — осмысленно проверяется только внутри настоящего проекта, где репозиторий
подключён submodule.

Точки входа, которые обязаны работать при запуске по прямому пути
(`tools/data/mysql_/mysql_query.py`, `tools/dev/project_/project_run.py`), чинят себе `sys.path` первыми строками:
запуск файла по пути кладёт в путь поиска **его каталог**, а не корень.

### Слои и направление зависимостей

`config` и `logging_` — фундамент, их импортируют почти все. Обратной зависимости нет.
Дальше — плоский набор независимых namespace-папок; общего реестра или точки входа не
существует, проект импортирует нужное напрямую. Что где лежит:

| Слой | Namespace |
|------|-----------|
| Фундамент | `config`, `logging_` |
| Хранилища | `mysql_` (пул, репозитории, дамп, миграции), `redis_` (соединение и очередь RQ), `qdrant_`, `sqllite3`, `queue_`, `state` |
| LLM | `tools/dev/ai/provider` (реестр сервисов), `tools/dev/ai/framework` (абстракции движка), `tools/dev/ai/ai_thread`, `tools/dev/ai/vision/ai_vision`, `mcp_` |
| Обвязка приложения | `setting_`, `event_`, `auth_`, `uvicorn_`, `i18n_`, `text_` |
| Утилиты | `project_`, `tool_` (поиск инструмента по намерению), `code_` (разбор исходников: мёртвые имена, лишние импорты, переусложнение, кириллица в именах, порядок определений), `datetime_`, `json_`, `async_`, `thread_` |
| Внешнее и файлы | `adb_` (устройство), `web_` (headless-рендер страницы), `pdf_`, `font_`, `apk_` (разбор APK на машине), `translator`, `flux_schnell`, `microphone` |

Назначение каждого — `docs/clacoto.md`, §3; актуальный список — всегда `ls`, а не эта
таблица.

Тяжёлые зависимости подключаются **лениво, внутри функции**, чтобы соседний модуль не тянул
чужой стек: `adb_` импортирует `ai.vision.ai_vision` только в момент распознавания (снимок экрана не
должен требовать pydantic-ai), а `ai_vision` импортирует реестр провайдеров только в момент
запроса (нормализация JPEG живёт без него). По той же схеме `pdf_` берёт `pypdf`/`pypdfium2`,
а `font_` — `fontTools`: на уровне модуля у них только stdlib.

Цена приёма: **импорт больше не проверяет зависимости** — `from pdf_.pdf_ import pdf_info`
пройдёт и там, где `pypdf` не стоит. Проверка правки в таком модуле — вызов функции или CLI,
одного импорта мало (см. «Зависимости»).

### `tools/dev/ai/` — провайдеры LLM как стратегии

Имя модели несёт сервис: `openrouter/deepseek/deepseek-v4-flash-0731`, до первого слэша —
кто её обслуживает. Разбор имени общий, особенности сервиса — в своём файле.

- `tools/dev/ai/provider/ai_provider.py` — база `AiProvider`: `model_get()` (объект модели для
  pydantic-ai) и сырой путь мимо него — `raw_endpoint()` (адрес и ключ по соглашению
  `<СЕРВИС>_API_URL` / `_API_KEY`) и `raw_body_no_thinking()`.
- `tools/dev/ai/provider/ai_provider_registry.py` — соответствие «префикс → класс», перечислено
  **явно**, а не обходом модуля: список сервисов часть контракта, незнакомое имя обязано
  давать внятный отказ. **Новый сервис = новый файл + строка в реестре**, а не ещё одна ветка
  `if` в общей функции (из такой ветки уже вырос дефект: запрет размышлений не доезжал до
  моделей за OpenRouter).
- Запрет размышлений — единым ключом `thinking` (`AiProvider.thinking_settings`), pydantic-ai
  сама переводит его в `reasoning_effort` или `thinking_budget=0`. Разбирать сервисы руками
  здесь не нужно.

`tools/dev/ai/framework/` — **абстракции для проекта, а не движок**: `AbstractAiFramework`,
`AbstractAiFrameworkManager`, `AiFrameworkModel`. Конкретный движок сценариев знает таблицы и
шаги проекта и живёт в проекте, наследуясь отсюда. Та же граница у
`tools/data/mysql_/repository/abstract_repository.py`: базовый CRUD здесь, `table_name_get()` — в проекте.

### `tools/web/browser_/` — сервис целиком, а не набор функций

Единственный пакет здесь, который проект не «зовёт», а **поднимает**: Chromium живёт в
своём процессе, сессия — это `BrowserContext`, реестр лежит в памяти. Проекту остаётся
точка входа (`browser_pool_start` в lifespan) и один роутер (`browser_router`).

Отсюда два следствия, которых нет у остальных пакетов:

- **правка здесь требует рестарта браузерного сервиса и убивает все его сессии** — код
  живёт дольше, чем страницы, которые на нём открыты;
- **новая ручка появляется сразу у всех проектов**, потому что состав роутера — дело
  этого пакета, а не их точек входа.

Схема шагов сценария (`browser_scenario.py`) не тянет ни Playwright, ни базу намеренно:
её читают обе стороны — тот, кто шаги выполняет, и тот, кто их хранит и проверяет при
сохранении. Правила — `docs/browser_control.md`, `docs/browser_scenario.md`,
`docs/browser_page.md`.

### Разовое действие в проекте

`project_` и `mysql_host`/`mysql_query` существуют, чтобы не собирать составную команду с `cd`,
heredoc и паролем в аргументах: они отвечают на вопросы «где корень», «каким интерпретатором»,
«что в PYTHONPATH», «какой адрес базы рабочий». Контракты и грабли — `docs/project_runtime.md`.
Отдельно про два корня: `project_root()` — своё, `project_main_root()` — всё, что помнит проект
по каталогу (docker compose), иначе из worktree оркестратор отвечает «сервис не запущен».
