"""
Раскладка слоя: как находят namespace-пакеты clacoto, когда они разложены по `harness/` и `tools/<тема>/`.

Проект кладёт на путь только корень слоя (переменной `PYTHONPATH`, строкой `sys.path.insert`
или `pythonpath` в pytest-ini) — а пакеты слоя лежат этажом глубже. Этот файл один раз
раскладывает этажи по `sys.path`: сам вызывается из `sitecustomize` (когда корень слоя
попал в `PYTHONPATH`), из корневого `conftest.py` (свои тесты) и из обвязок файлов-хуков
(когда хук запускают как файл). Повторный импорт ничего не делает.

⚠ Этот файл импортируется на старте каждого python-а, у которого корень слоя на пути
(`sitecustomize`), поэтому здесь только `os`/`sys`: `pathlib` подключается лениво внутри
функций, которым нужен `Path`, — на старте он не грузится вовсе.

Порядок записей — записью позже корня слоя: собственные пакеты проекта остаются
главными, `import config` в проекте находит проект `config`, а не слой (тень
`pkgutil.extend_path` при этом работает как раньше).

Три вопроса, на которые здесь отвечают, — в одном месте:
    где корень слоя            → `layer_root` (принимает и старую плоскую раскладку),
    какие каталоги положить    → `topic_dirs` (для путей), `layer_dirs` (для списков),
    как зовётся модуль по пути → `module_name` (тот же адрес и в старой раскладке).

Сама раскладка:
    <слой>/harness/           код Claude Code: `claude_`
    <слой>/tools/<тема>/      универсальные пакеты шести тем (data, web, media, service, system, dev)

⚠ Плагины живут вне слоя — каждый в своём маркетплейсе. Этаж плагина — его каталог
`harness/`: поиск по реестру установок (`~/.claude/plugins/installed_plugins.json`)
среди включённых плагинов, зависящих от clacoto (`clacoto_path_plugin_floors`).
Плагин без такой зависимости этажа не даёт, выключенный — не кладётся на путь:
репозиторий приезжает целиком каждой установкой, а расширение, замеченное молча,
работало бы в процессах, где его никто не просил. Адрес с этажа складывается вне
зависимости от включённости (`clacoto_path_module_name`): каталог этажа — не часть адреса.
"""
import os
import sys

# Корень этого checkout слоя: файл лежит в нём самом. Строка, не Path — старт дешевле.
CLACOTO_PATH_CORE = os.path.dirname(os.path.abspath(__file__))

# Каталог раскладки тем и этаж кода Claude Code — имена этого checkout, не наследуются.
CLACOTO_PATH_TOOLS = 'tools'
CLACOTO_PATH_PLUGIN = 'harness'
# Прежний каталог плагинов внутри слоя — только для адресов старых лет и старых проектов.
CLACOTO_PATH_PLUGINS = 'plugins'

# Признаки checkout слоя: новые — эти файлы, старые — плоская раскладка до переезда.
_MARKER_NEW = 'clacoto_path.py'
_MARKER_OLD = ('requirements.txt', 'project_/project_.py')

_SETUP_DONE = '_clacoto_path_done'

# Где Claude Code хранит решение «плагин включён»: файл пользователя (каталог можно
# переназначить переменной `CLAUDE_CONFIG_DIR`), затем файлы проекта — по возрастанию
# приоритета. Ключ вида `<имя>@<что угодно>` в словаре `enabledPlugins`.
CLAUDE_SETTINGS_DIR_ENV = 'CLAUDE_CONFIG_DIR'
CLAUDE_SETTINGS_PROJECT = ('.claude/settings.json', '.claude/settings.local.json')
_CLAUDE_SETTINGS_TRUE = ('1', 'true', 'yes', 'on')
_PLUGIN_ENABLED = {}          # кеш решения: настройки за прогон не меняются

# Реестр установок плагинов Claude Code: `<каталог настроек>/plugins/installed_plugins.json`;
# ключи — `<имя>@<маркетплейс>`, значения — список записей по объёмам или одна запись;
# у записи есть `installPath`. Этаж плагина — `<installPath>/harness`, если манифест
# `.claude-plugin/plugin.json` перечисляет зависимость от clacoto. Только `os`/`json` — старт дешёв.
_PLUGIN_INSTALLS_DIR = 'plugins'
_PLUGIN_INSTALLED_FILE = 'installed_plugins.json'
_PLUGIN_MANIFEST = '.claude-plugin/plugin.json'
_DEPENDS_ON = 'clacoto'       # имя зависимости, которое делает плагин расширением этого слоя
_PLUGIN_FLOORS = {}           # кеш поиска этажей: home -> [(имя, этаж)] — за прогон не меняются


def clacoto_path_plugin_enabled(name, cwd=None, home=None) -> bool:
    """Включён ли плагин `name` в настройках Claude Code — по имени каталога, без имён плагинов.

    Места, по возрастанию приоритета: `~/.claude/settings.json` пользователя (каталог
    может переназначать `CLAUDE_CONFIG_DIR`), затем `.claude/settings.json` и
    `.claude/settings.local.json` проекта — проект перекрывает пользователя. Ключ —
    `enabledPlugins`, имя вида `<name>@<что угодно>`; значение из более позднего места
    перекрывает прежнее, явный false выключает. Ключа нет нигде — выключен: «включено
    по умолчанию» и есть та поломка, из-за которой чужое расширение попадало в чужие
    процессы.

    Args:
        name: имя плагина — часть ключа реестра до `@` (например, `clacoto-dsh`).
        cwd: проект, чьи настройки смотреть; пусто — текущий каталог.
        home: дом, чьи настройки смотреть; пусто — `$HOME`.

    Returns:
        bool: включён ли плагин настройками.
    """
    try:
        here = str(cwd) if cwd else os.getcwd()
    except OSError:                       # каталог исчез — остаётся домашнее решение
        here = ''
    key = (str(name), here, str(home) if home else '')
    if key in _PLUGIN_ENABLED:
        return _PLUGIN_ENABLED[key]
    config = os.environ.get(CLAUDE_SETTINGS_DIR_ENV, '').strip()
    files = [os.path.join(config or os.path.join(str(home) if home else
                                                 os.path.expanduser('~'), '.claude'),
                          'settings.json')]
    if here:
        files.extend(os.path.join(here, *rel.split('/')) for rel in CLAUDE_SETTINGS_PROJECT)
    import json                           # лениво: настройки читают процессы с этажами плагинов
    state = False
    for setting in files:
        try:
            with open(setting, encoding='utf-8', errors='replace') as fh:
                plugins = json.load(fh).get('enabledPlugins')
        except (OSError, ValueError, AttributeError):     # нет файла / не JSON / не словарь
            continue
        if not isinstance(plugins, dict):
            continue
        prefix = f'{name}@'
        for one, value in plugins.items():
            if str(one).startswith(prefix):
                state = (value is True or
                         (isinstance(value, str) and value.strip().lower()
                          in _CLAUDE_SETTINGS_TRUE))
    _PLUGIN_ENABLED[key] = state
    return state


def clacoto_path_expand(core=None) -> list:
    """Разложить эту раскладку по `sys.path` и вернуть добавленные записи.

    Записи вставляются сразу за записью корня слоя (или в конец, если корня в пути нет):
    собственные пакеты проекта остаются выше, stdlib — ниже. Идемпотентно: уже стоящие
    записи не дублируются.

    Args:
        core: корень слоя; пусто — корень этого файла.

    Returns:
        list: строки sys.path, добавленные этим вызовом (пусто — всё уже стояло).
    """
    core_entry = str(core) if core else CLACOTO_PATH_CORE
    added = []
    # множество реализованных путей считаем один раз: realpath по всему sys.path на каждую
    # запись — это те самые лишние миллисекунды старта
    have = _real_paths()

    # Корень слоя — сам на пути: без него `import clacoto_path` следующего круга не найдёт.
    if os.path.realpath(core_entry) not in have:
        sys.path.append(core_entry)

    for entry in clacoto_path_topic_dirs(core):
        if os.path.realpath(entry) not in have:
            added.append(entry)
            _insert_after(core_entry, entry)
            have.add(os.path.realpath(entry))
    return added


def clacoto_path_layer_root(start=None):
    """Корень слоя по файлу или каталогу внутри него; старый плоский checkout тоже.

    Новый checkout узнаётся по этому файлу, старый (проекты держат pinned submodule) —
    по паре `requirements.txt` + `project_/project_.py`. Ошибочных срабатываний нет:
    каталог темы (`tools/dev`) второго признака не имеет.

    Args:
        start: файл или каталог внутри слоя; пусто — корень этого файла.

    Returns:
        Path: корень слоя; при пустом входе — корень этого файла.
    """
    from pathlib import Path    # лениво: на старте этот путь не проходит

    if not start:
        return Path(CLACOTO_PATH_CORE)
    here = os.path.abspath(str(start))
    if os.path.isfile(here):
        here = os.path.dirname(here)
    for base in _ancestors(here):
        if os.path.isfile(os.path.join(base, _MARKER_NEW)):
            return Path(base)
        if all(os.path.exists(os.path.join(base, part)) for part in _MARKER_OLD):
            return Path(base)
    return Path(CLACOTO_PATH_CORE)


def clacoto_path_topic_dirs(core=None) -> list:
    """Каталоги этой раскладки, которые должны стоять на пути: `harness/`, каждая тема `tools/`, этаж включённого плагина.

    Строки (для `sys.path`); списки пакетов даёт `layer_dirs`. Темы и этажи плагинов находятся
    списком (темы — каталогами `tools/`, этажи — реестром установок), а не списком из головы:
    новая тема или новый плагин — это папка или установка, а не правка этого файла.
    Старая плоская раскладка даёт пустой список: там всё и так лежит в корне.
    """
    core = str(core) if core else CLACOTO_PATH_CORE
    dirs = []
    plugin = os.path.join(core, CLACOTO_PATH_PLUGIN)
    if os.path.isdir(plugin):
        dirs.append(plugin)
    tools = os.path.join(core, CLACOTO_PATH_TOOLS)
    if os.path.isdir(tools):
        try:
            with os.scandir(tools) as it:
                dirs.extend(sorted(
                    entry.path for entry in it
                    if entry.is_dir() and not entry.name.startswith(('__', '.'))))
        except OSError:
            pass
    # Этажи установленных плагинов: `<installPath>/harness` плагинов, зависящих от clacoto.
    # Кладётся на путь этаж только включённого плагина (`clacoto_path_plugin_enabled`):
    # репозиторий приезжает целиком каждой установкой, и без этого правила точки расширения
    # чужих плагинов молча попадали бы в процессы слоя, где их никто не включал. Свой
    # запускатель плагина кладёт этаж через PYTHONPATH сам — там раскладка его не дублирует.
    for name, floor in clacoto_path_plugin_floors():
        if clacoto_path_plugin_enabled(name):
            dirs.append(floor)
    return dirs


def clacoto_path_layer_dirs(core=None) -> list:
    """Каталоги-пакеты слоя для списков и меток: та же витрина, что была у плоского корня.

    Новая раскладка выставляет пакеты с обоих этажей (`harness/*`, `tools/<тема>/*`) плюс
    то, что всегда лежало в корне (`docs`, `bin`); старая — детей корня как раньше.
    """
    from pathlib import Path    # лениво: список пакетов нужен спискам, не старту

    core = Path(str(core) if core else CLACOTO_PATH_CORE)
    dirs = _child_dirs(core)
    if (core / CLACOTO_PATH_TOOLS).is_dir() or (core / CLACOTO_PATH_PLUGIN).is_dir():
        dirs = [d for d in dirs if d.name not in (CLACOTO_PATH_TOOLS, CLACOTO_PATH_PLUGIN)]
        for base in (Path(one) for one in clacoto_path_topic_dirs(str(core))):
            dirs.extend(_child_dirs(base))
    return sorted(set(dirs), key=lambda p: p.name)


def clacoto_path_module_name(where, core=None) -> str:
    """Имя модуля по пути к файлу: `tools/dev/tool_/tool_find.py` → `tool_.tool_find`.

    Адрес модуля не зависит от этажа раскладки — и в старом плоском checkout, и рядом с
    точкой входа `cct` модуль зовётся одинаково. Пути проекта (не слоя) возвращаются как
    лежали: этажа раскладки у них нет.

    Args:
        where: путь к .py (или module-строка через `/`) относительно корня слоя или абсолютный.
        core: корень слоя; нужен только для абсолютных путей вне этого checkout.

    Returns:
        str: имя вида `package.module`; без `.py` на конце.
    """
    text = _strip_plugin_floor(str(where))     # этаж плагина из реестра — не часть адреса
    text = text.replace(os.sep, '/')
    if text.endswith('.py'):
        text = text[:-3]
    parts = [p for p in text.split('/') if p not in ('', '.')]
    if parts and parts[-1] == '__init__':
        parts = parts[:-1]
    if parts and parts[0] == CLACOTO_PATH_PLUGINS and parts[2:3] == [CLACOTO_PATH_PLUGIN]:
        # Прежний этаж плагина внутри слоя — не часть адреса: адрес модуля не меняется
        # от переезда пакета в соседний плагин (строки статистики старых лет).
        parts = parts[3:]
    if parts and parts[0] == CLACOTO_PATH_PLUGIN:
        parts = parts[1:]
    elif parts and parts[0] == 'plugin':
        parts = parts[1:]                           # прежний этаж: строки статистики старых лет
    elif len(parts) > 2 and parts[0] == CLACOTO_PATH_TOOLS:
        parts = parts[2:]
    return '.'.join(parts)


def clacoto_path_module_path(module: str, core=None):
    """Файл модуля по имени: `tool_.tool_find` → `.../tools/dev/tool_/tool_find.py`; нет — None.

    Тот же адрес, что печатает `module_name`, в обе стороны и для обеих раскладок — по нему
    статистика решает, чей модуль (слой или этот проект).
    """
    from pathlib import Path    # лениво: адрес модуля статистике нужен, не старту

    parts = str(module).split('.')
    if not parts or parts == ['']:
        return None
    core = str(core) if core else CLACOTO_PATH_CORE
    # Этажи плагинов складываются в адреса независимо от включения: адрес по известному
    # имени обязан найтись, даже когда этаж не лежит на пути, — раскладка здесь не для импорта.
    floors = clacoto_path_topic_dirs(core)
    floors += [one for _, one in clacoto_path_plugin_floors() if one not in floors]
    for base in [core, *floors]:
        target = os.path.join(base, *parts)
        if os.path.isfile(target + '.py'):
            return Path(target + '.py')         # модуль — файл
        if os.path.isfile(os.path.join(target, '__init__.py')):
            return Path(target)                 # модуль — пакет
    return None


def clacoto_path_owner(base, path) -> str:
    """Имя области-пакета, которой принадлежит файл внутри корня (слой или каталог инструментов).

    Считает область по относительному пути: `tools/dev/tool_/tool_find.py` → `tool_`,
    `harness/claude_/hook/...` → `claude_`, плоский путь → первый компонент, как раньше.
    Файл с этажа плагина из реестра — область-пакет под этажом (одного файла под этажом
    мало: области-пакета нет); прежний каталог плагинов внутри слоя сворачивается так же
    (строки статистики старых лет).
    """
    text = str(path).replace(os.sep, '/')
    stripped = _strip_plugin_floor(text)
    if stripped == text:                      # пути с этажом нет: rel по base, как раньше
        rel = os.path.relpath(text, str(base)).replace(os.sep, '/')
    else:
        parts = [p for p in stripped.split('/') if p not in ('', '.')]
        return parts[0] if len(parts) > 1 else ''
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if parts and parts[0] == CLACOTO_PATH_PLUGINS and parts[2:3] == [CLACOTO_PATH_PLUGIN]:
        # Прежний этаж плагина — не часть адреса: область — пакет под ним.
        parts = parts[3:]
    if parts and parts[0] == CLACOTO_PATH_TOOLS:
        return parts[2] if len(parts) > 3 else ''
    if parts and parts[0] == CLACOTO_PATH_PLUGIN:
        return parts[1] if len(parts) > 2 else ''
    return parts[0] if parts else ''


# ------------------------------------------------------------------ internals


def clacoto_path_plugin_floors(home=None) -> list:
    """Все этажи установленных плагинов: `(имя, `<installPath>/harness`)` для тех, что зависят от clacoto.

    Реестр установок — `<каталог настроек>/plugins/installed_plugins.json` (каталог настраивается
    `CLAUDE_CONFIG_DIR`); ключ `<имя>@<маркетплейс>`, значение — список записей по объёмам или
    одна запись. Этажом считается `harness/` установки, если её манифест `.claude-plugin/plugin.json`
    перечисляет зависимость от clacoto (`clacoto`, `clacoto@<маркетплейс>` или объект с полем `name`).

    Включённость сюда не входит: адрес с этажа складывается и для выключенного плагина, а на путь
    этаж кладёт `clacoto_path_topic_dirs` только у включённого. Поиск кэшируется на процесс: реестр
    и манифесты за прогон не меняются, а стартовая цена — два-три файла `os`/`json`.
    """
    key = home if home is not None else os.path.expanduser('~')
    if key not in _PLUGIN_FLOORS:
        floors = []
        for name, install in _plugin_install_entries(key):
            floor = os.path.join(install, CLACOTO_PATH_PLUGIN)
            if os.path.isdir(floor) and _plugin_depends_on_clacoto(install):
                floors.append((name, os.path.abspath(floor)))
        _PLUGIN_FLOORS[key] = floors
    return _PLUGIN_FLOORS[key]


def _plugin_install_entries(home: str) -> list:
    """Пары `(имя, installPath)` из реестра установок: ключ `<имя>@<маркетплейс>`, значение — список записей или одна запись."""
    base = os.environ.get(CLAUDE_SETTINGS_DIR_ENV) or os.path.join(home, '.claude')
    try:
        import json    # лениво: старту слоя json не нужен, пока плагинов не устанавливали
        with open(os.path.join(base, _PLUGIN_INSTALLS_DIR, _PLUGIN_INSTALLED_FILE), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    rows = data.get('plugins') if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        rows = data if isinstance(data, dict) else {}   # плоский словарь ключей тоже принимается
    out = []
    for key, value in rows.items():
        if not isinstance(key, str) or '@' not in key:
            continue
        for entry in (value if isinstance(value, list) else [value]):
            if isinstance(entry, dict) and isinstance(entry.get('installPath'), str) and entry['installPath']:
                out.append((key.split('@', 1)[0], entry['installPath']))
    return out


def _plugin_depends_on_clacoto(install_path: str) -> bool:
    """Перечисляет ли манифест плагина `.claude-plugin/plugin.json` зависимость от clacoto.

    Зависимость — строка (`clacoto` или `clacoto@<маркетплейс>`) или объект с полем `name`
    того же вида; словарь зависимостей принимается по ключам.
    """
    try:
        import json    # тот же ленивый импорт, что и в реестре установок
        with open(os.path.join(install_path, _PLUGIN_MANIFEST), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    deps = data.get('dependencies') if isinstance(data, dict) else None
    if isinstance(deps, dict):
        deps = list(deps)
    if not isinstance(deps, (list, tuple)):
        return False
    for dep in deps:
        name = dep if isinstance(dep, str) else (dep.get('name') if isinstance(dep, dict) else None)
        if isinstance(name, str) and (name == _DEPENDS_ON or name.startswith(_DEPENDS_ON + '@')):
            return True
    return False


def _strip_plugin_floor(where) -> str:
    """Путь без префикса найденного этажа плагина: каталог этажа — не часть адреса модуля.

    Абсолютный путь установки (`<installPath>/harness/<пакет>/…`) теряет всё до этажа
    включительно; прежний относительный вид (`plugins/<имя>/harness/…`) срезается выше,
    в `module_name` и `owner`. Префикса нет — строка как есть.
    """
    text = str(where).replace(os.sep, '/')
    for _, floor in clacoto_path_plugin_floors():
        prefix = floor.replace(os.sep, '/') + '/'
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def _real_paths() -> set:
    """Реализованные пути всего sys.path (PYTHONPATH бывает относительным)."""
    cwd = os.getcwd()
    return {os.path.realpath(item or cwd) for item in sys.path}


def _insert_after(anchor: str, entry: str):
    """Вставить `entry` сразу за записью `anchor`; нет якоря — в конец (тень проекта важнее порядка)."""
    want = os.path.realpath(anchor)
    index = -1
    for i, item in enumerate(sys.path):
        if os.path.realpath(item or os.getcwd()) == want:
            index = i
    if index < 0:
        sys.path.append(entry)
        return
    sys.path.insert(index + 1, entry)


def _ancestors(here: str) -> list:
    """Каталог и все его родители до корня файловой системы."""
    out = [here]
    while True:
        parent = os.path.dirname(here)
        if parent == here:
            return out
        out.append(parent)
        here = parent


def _child_dirs(base):
    """Неслужебные подкаталоги: без скрытых и без `__pycache__`."""
    try:
        return [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(('__', '.'))]
    except OSError:
        return []


# ------------------------------------------------------------------ setup на импорте

# Импорт уже был (второй заход в том же процессе) — путь не трогаем.
if not getattr(sys.modules[__name__], _SETUP_DONE, False):
    clacoto_path_expand()
    setattr(sys.modules[__name__], _SETUP_DONE, True)
