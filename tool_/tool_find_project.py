"""
Проектный поиск инструментов словами: общий `tool_find` плюс то, что видит только проект.

Решение Хозяина от 2026-12-02: у каждого проекта может быть свой поиск словами
(`bin/cai find "<что нужно>"`), он обязан включать общий `tool_find`, а не заменять его
местным ранжировщиком, и все такие поиски наследуют **один** абстрактный базовый класс,
который лежит здесь.

Зачем база. До неё каждый проект собирал механику сам: `cai_find` держал свой индекс по
докстрингам **модулей** и звал общий слой `subprocess`-ом (`python -m tool_.tool_find`),
а второй проект приписал бы к нему третий вариант той же склейки. Здесь общее: делегирование
`tool_find()` **в процессе** — не через подпроцесс, ранжирование остаётся одним инструментом;
заголовок `Корни поиска:` с проектными корнями; постановка сильных местных находок поверх
чужой выдачи; откат на местное ранжирование, когда общий слой не позвался; карта и разбор
аргументов. От наследника зависят два слова — где лежат его инструменты и как их зовёт
человек.

Почему у выдачи две половины. Общий слой ранжирует по докстрингам **функций**, а намерение
модуля проекта живёт в докстринге **модуля** (первая строка, та же, что в `bin/cai list`).
Туда `tool_find` не заглядывает, и поиск, ограниченный одним общим слоем, теряет модуль, о
котором человек и спрашивает. Поэтому поверх ранжированного списка ставятся свои находки,
которых в нём нет, — см. `local()`.

Многошаговый запрос («…, потом …») база отвечает цепочкой, как `tool_find_steps`: тот же
закон для всех входов. Свои находки участвуют в шагах на равных с общими: запись местного
индекса, которой цепочка не умеет читать (`kind`/`where`/`coverage`), база дописывает их на
лету (`_chain_hit`). Шаг, выбравший функцию общего слоя, которую проект импортирует, база
переставляет на свою обёртку — инструмент, которым проект и пользуется, — с пометкой
`wraps:` (`_wrapped`). Плоский список остаётся по флагу `--flat`.

⚠⚠ Класс написан заранее, до второго наследника: `docs/code_rules.md` §4.2 зовёт
абстракцию на третьем повторе, а здесь это **база запланированного семейства** — у каждого
проекта со своими инструментами будет свой поиск словами, наследующий этот класс, и это
решение Хозяина от 2026-12-02. Первый наследник — `cai_find` из `cashier-service-ai`, за ним
остальные. По той же причине `code_overengineering` показывает у класса `single_impl`: в этом
репозитории у базы пока лишь тестовая подделка, а живых наследников в чужих репозиториях он
не видит. Отложить базу до приезда второго значит оставить каждый проект при его половине
склейки.

Подробности и пример подключения — `docs/tool_find.md`, раздел «Проектный поиск».
"""
import os
import sys

from abc import ABC, abstractmethod
from pathlib import Path

# Файл запускают и путём (`python3 py_modules/tool_/tool_find_project.py`). Тогда первым
# в путях лежит каталог файла, и `import tool_` находит соседний модуль вместо пакета.
if __package__ in (None, ''):
    _here = str(Path(__file__).resolve().parent)
    sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ⚠ Приватные `_roots`/`_roots_line` взяты намеренно: заголовок `Корни поиска:` обязан
# быть тем же текстом, что печатает CLI общего слоя, а не его вторым вариантом (там же и
# правила: корень с нулём записей в заголовок не попадает). Печать же берётся публичными
# `tool_find_text`/`tool_find_map_text` — второй реализации формата здесь нет.
from tool_.tool_find import (TOOL_FIND_LIMIT, TOOL_FIND_WEAK, _roots, _roots_line, _run,
                             tool_find, tool_find_map, tool_find_map_text, tool_find_text)
from tool_.tool_find_affinity import tool_find_wraps

# Цепочка берётся у `tool_find_steps` как есть: нарезка шагов, голосование формулировок и
# формат шагов — его; второй реализации здесь нет. Задача базы — подставить в `search`
# свой поиск (чтобы находки местных модулей участвовали в шагах) и дописать своей находке
# поля, которые цепочка читает (`_chain_record`).
from tool_.tool_find_steps import tool_find_steps, tool_find_steps_split, tool_find_steps_text

# Сколько своих находок ставить над делегированным выводом. ⚠ Мало: первое читают
# первыми, и местный индекс, поставивший десяток своих модулей, заглушил бы готовый
# инструмент из `py_modules` — то самое, против чего этот поиск и затеян.
TOOL_FIND_PROJECT_PREPEND = 3

# Порог, с которого своя находка считается сильной: два полных слова в описи модуля
# (или одно в имени) — намерение, а не шум. То же число, что держал `cai_find`.
TOOL_FIND_PROJECT_STRONG = 2.0

# Поле имени в блоке своих находок — та же таблица, что печатает `bin/cai list`.
TOOL_FIND_PROJECT_WIDTH = 20


class ToolFindProject(ABC):
    """Поиск инструментов одного проекта: общий слой + свои корни + свои находки.

    Наследник обязан назвать два метода — `roots()` и `entry()`; по желанию добавляет
    `local()` (что проект знает такого, чего общий слой не индексирует), `docs()` и
    `limit`. Ранжирование, заголовок, склейка, откат, карта и разбор аргументов — здесь,
    в наследнике их быть не должно.

    Имена методов без префикса модуля: правило §1 `code_rules.md` держит имена верхнего
    уровня, а здесь контекст уже назван классом — `cai_find.roots()` из чужого модуля
    читается лучше, чем `cai_find.cai_find_roots()`.

    Быстрое подключение — `tool_find_project_main`, свой `argparse` наследнику не нужен.

    ⚠ Общий слой зовётся в процессе, опись корней кэшируется `tool_find` на весь запуск.
    Местный же индекс (`local()`) читается на каждый вызов: долгим индексом проекта стоит
    поделиться через `functools.lru_cache` у себя.
    """

    # Сколько кандидатов показывать — он же умолчание для `--limit`.
    limit: int = TOOL_FIND_LIMIT

    # Порог и потолок местной надставки: смысл — у констант модуля.
    strong: float = TOOL_FIND_PROJECT_STRONG
    prepend: int = TOOL_FIND_PROJECT_PREPEND

    # Что было в последнем `search()`: запрос и причина молчания общего слоя (пусто —
    # слой жив). `show()` печатает по списку находок и без этого не знает, каким запросом
    # мерить слабость и стоит ли объяснять пустую выдачу.
    _ask: tuple = ('', None)

    @abstractmethod
    def roots(self) -> list:
        """Корни инструментов проекта — каталоги, чьи подкаталоги namespace-ы.

        Обычно это `<корень репозитория>/src`. Пути уходят в `tool_find` как `--root`:
        корень репозитория сюда класть не надо, с ним в опись попадут служебные ветки.
        """

    @abstractmethod
    def entry(self) -> str:
        """Как человек зовёт этот поиск — `bin/cai find`. Нужен в подсказке и в `--map`."""

    def docs(self) -> list:
        """Каталоги документации проекта сверх `roots()`; по умолчанию их нет.

        Темы читаются из `<каталог>/docs/readme.md` тем же `tool_catalog`, что и код,
        поэтому каталог держите лёгким: обход заглянет и под него. Обычно здесь
        репозиторий с собственной таблицей тем, которой нет ни в `src`, ни в `py_modules`.
        """
        return []

    def local(self, query: str, limit: int) -> list[dict]:
        """Находки, которых нет в общем слое; по умолчанию их нет — поиск только общий.

        Здесь место тому, что `tool_find` не индексирует: первая строка докстринга
        модуля, реестр модулей проекта. Запись обязана нести `summary` и путь модуля —
        `where` (относительно корня, как в описи `tool_find`), абсолютный `path` или
        дот-имя `module` (`ci_.cashier_ci_which`), — плюс `name` (для модуля — его файл
        без `.py`) и `score` местного ранжирования.

        ⚠ На поверхность попадают только находки с `score >= strong` и не больше
        `prepend` штук: над общим ответом читают первыми. Запись без `score` считается
        сильной — её отобрал сам проект, ранжировать её нечем.
        """
        return []

    def search(self, query: str, limit=None) -> list[dict]:
        """Найти инструментом проекта: общий слой по своим корням, свои находки первыми.

        Args:
            query: что нужно сделать, обычными словами.
            limit: сколько кандидатов; пусто — `limit` класса.

        Returns:
            list[dict]: находки `tool_find()` по `py_modules` и корням проекта (порядок
            общий, ранжирование общее), а над ними — не больше `prepend` своих находок,
            которых в них нет; общего слоя это касается ровно в `limit` штук. Когда общий
            слой не позвался (нет `py_modules`, упал импорт), возвращаются только свои:
            поиск не обрывается, а говорит человеку в `stderr` почему.
        """
        mine, shared, failed = self._halves(query, self._cap(limit))
        self._ask = (query, failed)

        self._log(query, mine + shared)

        if failed is not None:  # печать — дело вызывающего: `show()` скажет то же в выдаче
            print(f'⚠ общий поиск не позвался ({failed}) — ищу только по своим',
                  file=sys.stderr)

        return mine + shared

    def _chain(self, query: str) -> dict | None:
        """Цепочка для многошагового запроса: `tool_find_steps` поверх поиска проекта; None, если шаг один.

        Тот же закон, что у общего слоя: `tool_find_steps_split` даёт больше одного шага —
        запрос многошаговый, и отвечать надо цепочкой, а не мешком слов, где слова одного
        шага топят другой (`tool_find_steps`). Один шаг — None: выдача остаётся обычным
        ранжированным списком, байт в байт как была.

        Пошаговый поиск — не `search()`, а `_halves` с обёрткой `_chain_hit`: цепочка зовёт
        поиск несколько раз на шаг (формулировки, проверка частей при мягкой нарезке), а
        `search()` на каждый вызов пишет запись в журнал — цепочка записала бы один запрос
        раз десять. Журнал цепочки — по событию на шаг, как делает `tool_find_steps`, его
        ведёт `main()`.

        ⚠ Общий слой, который не позвался ни на одном шаге, говорит причину один раз в
        `stderr`: цепочка, где все шаги закрыты только своим индексом, без этой строки
        выглядела бы удачным ответом.
        """
        failed: list[Exception] = []

        def probe(text: str, limit: int) -> list[dict]:
            mine, shared, error = self._halves(text, limit)
            if error is not None:
                failed.append(error)
            return [self._chain_hit(hit) for hit in mine + shared]

        if len(tool_find_steps_split(query, search=probe)) < 2:
            return None

        result = tool_find_steps(query, roots=self._roots_all(), search=probe)
        if failed:
            print(f'⚠ общий поиск не позвался ({failed[0]}) — в цепочке только свои находки',
                  file=sys.stderr)
        return self._wrapped(result)

    def _wrapped(self, result: dict) -> dict:
        """Выбор шага — обёртка проекта: тот инструмент, которым проект и пользуется.

        Если выбор шага — функция общего слоя, которую модуль проекта импортирует
        (скан импортов — `tool_find_wraps`, тот же обход, что у связанности), и этот
        модуль рядом в находках, шагом правит он, а обёрнутая функция уходит в пометку
        `wraps:`. Обёртки нет в находках — выбор не трогаем: значит, в её докстринге нет
        слов намерения, и выдать вслепую чужой адрес честнее уверенной подсказки не про то.

        Слабость шага считается до перестановки и здесь не правится: перестановка — выбор
        формулировки запуска, а не покрытие запроса.
        """
        wraps = tool_find_wraps(self._roots_all())
        for step in result['steps']:
            found = step['found']
            if not wraps or not found:
                continue
            for hit in found:
                if hit['kind'] != 'func' or 'run' in hit:  # тема, своя или уже проектная
                    continue
                way = (wraps.get((hit['where'], hit.get('name', '')))
                       or wraps.get((hit['where'], '*')))
                alt = next((a for a in found if a['where'] == way and a is not hit), None)
                if way and alt:
                    alt['wraps'] = f"{hit['where']}:{hit['name']}"
                    if alt is not found[0]:
                        step['found'] = [alt] + [x for x in found if x is not alt]
                    break
        return result

    def _chain_text(self, result: dict) -> str:
        """Выдача цепочки: тот же `tool_find_steps_text`, плюс строка корней и упоминание `--flat`.

        Формат шагов — один, общий со слоем (`tool_find_steps_text`), здесь только шапка
        корней как в `show()` и подсказка под цепочкой: без неё человек, которому нужен
        обычный список, не узнает, что он всё ещё есть.
        """
        return '\n\n'.join([
            _roots_line(_roots(self._roots_all())[0]),
            tool_find_steps_text(result),
            f'Одним ранжированным списком — `{self.entry()} --flat`; там слова соседних '
            'шагов смешивают ранжирование.'])

    def _chain_hit(self, hit: dict) -> dict:
        """Своя находка — записью цепочки; запись общего слоя (`kind` есть) возвращается как есть.

        Строку шага и признак слабости цепочка строит по полям `kind`/`where`/`coverage`,
        которых у записей местного индекса нет: без `kind` формат шага падает, а шаг,
        закрытый сильным местным модулем, считался бы слабым (в `local()` на поверхность
        попадают только находки с `score >= strong` — покрытие их принимается полным).
        Копия, а не правка на месте: `show()` различает свои и общие по отсутствию `kind`,
        подменять его в выдаче нельзя.
        """
        if 'kind' in hit:
            return hit

        record = {**hit, 'kind': 'module', 'where': _hit_path(hit, self._roots_all()),
                  'coverage': 1.0, 'weight': _score(hit, self.strong)}
        raw = hit.get('path') or hit.get('where') or ''
        if raw and record['where'].endswith('.py'):
            # та же строка запуска, что печатает плоский список: шаг, выбравший обёртку,
            # обязан показать, её звать (`_run` сам решает, `bin/…` или `python -m …`).
            for base in self._roots_all():
                if str(base) and Path(base).resolve() in Path(raw).resolve().parents:
                    record['run'] = _run(Path(base), record['where'])
                    break
        return record

    def _log(self, query: str, hits: list[dict]) -> None:
        """Запись поиска в журнал статистики (`tool_usage`): запрос и верхние находки-модули."""
        from tool_.tool_usage import TOOL_USAGE_HITS, tool_usage_key, tool_usage_log
        keys = list(dict.fromkeys(key for key in (tool_usage_key(hit) for hit in hits) if key))[:TOOL_USAGE_HITS]
        # Качество — по общему слою: у своих находок `coverage` нет; сильная своя — уже не слабо.
        best = max((hit.get('coverage', 0.0) for hit in hits if 'kind' in hit), default=0.0)
        own = any('kind' not in hit for hit in hits)
        tool_usage_log('find', os.path.basename(self.entry().split()[0]), query=query,
                       hits=keys, n=len(hits), best=round(best, 2),
                       weak=best < TOOL_FIND_WEAK and not own)

    def show(self, hits: list[dict]) -> str:
        """Выдача найденного текстом — тем же форматом, что печатает CLI `tool_find`.

        Свои находки отличаются от записей `tool_find()` отсутствием `kind`: только они
        и печатаются блоком «местный индекс добавляет первыми», остальное — делегированный
        список, слово в слово общий формат. Запрос и причину молчания общего слоя строка
        берёт из последнего `search()`: `show()` видит только список.

        Args:
            hits: то, что вернул `search()` (или его часть — выдача строится по списку).

        Returns:
            str: заголовок `Корни поиска: …` (свои корни первыми, общий слой последним),
            ниже — блок своих находок, ниже — ранжированный список `tool_find`. Слабый
            запрос, как в общем слое, кончается честным предупреждением и картой
            namespace-ов и тем.
        """
        query, failed = self._ask
        mine = [hit for hit in hits if 'kind' not in hit]
        shared = [hit for hit in hits if 'kind' in hit]
        blocks = [_roots_line(_roots(self._roots_all())[0])]

        if mine or failed is not None:  # о причине молчать нельзя: список выглядит полным
            blocks.append(_local_block(mine, failed))
        if shared:
            blocks.append(tool_find_text(shared))

        # Когда общий слой не позвался, причина уже названа блоком выше, а покрытие
        # мерить нечем: свои находки ранжированы местным индексом, не `coverage`.
        if failed is None:
            best = max((hit.get('coverage', 0.0) for hit in shared), default=0.0)
            if best < TOOL_FIND_WEAK:
                chart = tool_find_map(roots=self._roots_all(), warn=False)
                blocks.append(self._weak_note(query, best) + '\n\n'
                              + tool_find_map_text(chart))

        return '\n\n'.join(blocks)

    def main(self, argv=None) -> None:
        """CLI: `<entry> «намерение» [--limit N] [--map] [--flat]` — слова и флаги разбирает база.

        Точка входа проекта: в `bin/cai find` достаточно `tool_find_project_main(CaiFind)`.
        Без слов подсказка уходит в `stderr` кодом 2 — так поиск не притворяется удавшимся
        списком.

        Многошаговый запрос («…, потом …», «…; …») отвечает цепочкой шагов, как
        `tool_find_steps`: каждый шаг ищется своим запросом и слова соседних шагов его
        не топят. `--flat` — один ранжированный список, как было до цепочек.
        """
        import argparse

        ap = argparse.ArgumentParser(
            prog=self.entry(),
            description='Найти инструмент проекта и общего слоя по намерению, '
                        'сказанному словами.')
        ap.add_argument('query', nargs='*', help='что нужно сделать, обычными словами')
        ap.add_argument('--limit', type=int, default=self.limit,
                        help='сколько кандидатов показать (в плоском списке)')
        ap.add_argument('--map', action='store_true',
                        help='не искать, а показать карту namespace-ов и тем')
        ap.add_argument('--flat', action='store_true',
                        help='ответить один ранжированный список, не резать запрос на шаги')
        ns = ap.parse_args(argv)

        if ns.map:
            print(tool_find_map_text(tool_find_map(roots=self._roots_all())))
            return

        if not ns.query:
            print(f'usage: {self.entry()} "<что нужно>"   '
                  f'(карта тем — {self.entry()} --map)', file=sys.stderr)
            raise SystemExit(2)

        query = ' '.join(ns.query)

        if not ns.flat:
            chain = self._chain(query)
            if chain is not None:
                print(self._chain_text(chain))
                # Журнал — по событию на шаг, как у `tool_find_steps`: единым запросом
                # цепочка не искалась, а целым запросом в журнале она выглядела бы
                # неудачным поиском. Двойной записи нет: проб цепочки `_halves` не пишет.
                for step in chain['steps']:
                    self._log(step['text'], step['found'])
                return

        print(self.show(self.search(query, limit=ns.limit)))

    def _halves(self, query: str, cap: int) -> tuple[list[dict], list[dict], Exception | None]:
        """Две половины выдачи: свои находки (свои — в смысле «не видимые общим слоем») и общие.

        Живой общий слой решает, что показывать первыми: свои находки остаются своими,
        только пока их нет в его списке. Когда слой не позвался, `shared` пуст, `mine` —
        весь местный ответ до `cap` (делить его на «сильные» нечего, конкурента нет), а
        причину говорит вызывающий: `search()` — в `stderr`, `show()` — блоком над выдачей.

        ⚠ Местный индекс читается и при живом общем слое: только так видно, какие свои
        модули остались невидимыми.
        """
        roots = self._roots_all()

        try:
            shared = tool_find(query, limit=cap, roots=roots)
            failed = None
        except Exception as exc:  # слой может быть недоступен вовсе: чужой venv, битый импорт
            shared, failed = [], exc

        hits = self.local(query, cap)

        if failed is not None:
            return hits[:cap], shared, failed

        mine = [hit for hit in hits if _score(hit, self.strong) >= self.strong]
        fresh = _unseen(mine, shared, roots)
        # Сильная своя находка, чей модуль общий слой тоже показал, уходит как дубль — но его
        # запись в общем списке может стоять внизу: опись ранжирует функции, а намерение модуля
        # живёт в его докстринге. Её поднимаем наверх общего списка, иначе лучший кандидат
        # оказывался 10-м из 15 (найдено пробой `tool_usage_probe`, 2026-12-02).
        # Порядок верха — по местному счёту: своя находка или поднятая общая запись её модуля.
        top = []
        for hit in mine:
            if any(hit is f for f in fresh):
                top.append(hit)
                continue
            path = _hit_path(hit, roots)
            lifted = next((h for h in shared if _hit_path(h, roots) == path
                           and not any(h is t for t in top)), None)
            if lifted is not None:
                top.append(lifted)
        top = top[:self.prepend]
        return top, [hit for hit in shared if not any(hit is t for t in top)], None

    def _roots_all(self) -> list:
        """Корни поиска: инструменты проекта, потом его документация; общий слой добавит `tool_find`."""
        return [*self.roots(), *self.docs()]

    def _cap(self, limit) -> int:
        """Сколько кандидатов искать: переданное `limit` или `limit` класса."""
        return self.limit if limit is None else limit

    def _weak_note(self, query: str, best: float) -> str:
        """Честное «не нашлось»: вместо выдуманной выдачи — подсказка и карта ниже."""
        about = f' «{query}»' if query else ''
        return (f'⚠ Запрос{about} покрыт слабо (качество совпадений {best:.0%}) — '
                'выдаче выше верить не стоит: слова совпали обрывками, а не целиком.\n'
                '  Возьмите namespace или тему с карты ниже и спросите ещё раз теми '
                f'словами, которыми описан модуль; полный список — `{self.entry()} --map`.')


def tool_find_project_main(cls: type, argv=None) -> None:
    """Подключить вход проекта в три строки: собрать класс и разобрать `argv`.

    Проектный файл поиска:

        class CaiFind(ToolFindProject):
            def roots(self): return [cai_index_root() / 'src']
            def entry(self): return 'bin/cai find'
            def local(self, query, limit): return cai_find_local(query, limit=limit)

        if __name__ == '__main__':
            tool_find_project_main(CaiFind)

    Ровно то же делает `bin/cai find`, и то же удобно `python -m cai_.cai_find`: разбор
    аргументов, выдача и код возврата — в базе, здесь только класс.

    Args:
        cls: наследник `ToolFindProject` — класс, не экземпляр.
        argv: аргументы; пусто — `sys.argv[1:]`, как у `argparse`.
    """
    cls().main(argv)


def _score(hit: dict, strong: float) -> float:
    """Вес своей находки; у записи без поля он взят равным порогу: её отобрал сам проект."""
    return float(hit.get('score', strong))


def _hit_path(hit: dict, roots) -> str:
    """Путь модуля находки относительно корня: `where` общего слоя или `path`/`module` своего."""
    raw = str(hit.get('where') or hit.get('path') or '')
    if not raw and hit.get('module'):  # дот-имя из индекса модулей: `ci_.cashier_ci_which`
        raw = str(hit['module']).replace('.', '/') + '.py'
    if not raw:
        return ''

    way = Path(raw)
    if not way.is_absolute():
        return way.as_posix()

    for base in roots:
        try:
            return way.resolve().relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            continue

    return way.as_posix()


def _unseen(hits: list[dict], shared: list[dict], roots) -> list[dict]:
    """Свои находки, которых нет в делегированном выводе; дедупликация по `путь:имя`.

    Общая находка полнее — за ней вся опись, — поэтому своя запись уходит, если общий
    слой показал **тот же модуль** (находка про модуль: имя совпадает с файлом или
    пустое) либо **ту же функцию** (находка про функцию). Иначе местный индекс
    повторял бы то, что человек уже видит ниже, и называл это своим.
    """
    pairs = {(_hit_path(hit, roots), hit.get('name', '')) for hit in shared}
    modules = {path for path, _ in pairs}

    out = []
    for hit in hits:
        path, name = _hit_path(hit, roots), hit.get('name', '')
        about_module = not name or name == Path(path).stem
        if (path, name) in pairs or (about_module and path in modules):
            continue
        out.append(hit)

    return out


def _local_block(hits: list[dict], failed: Exception | None) -> str:
    """Блок своих находок над общим списком: та же таблица, что у `bin/cai list`.

    Пустой список с причиной — случай отдельный: мёртвый общий слой и молчаливый местный
    индекс. Блок остаётся одной строкой причины, чтобы пустая выдача не выглядела удачным
    ответом.
    """
    if failed is not None:
        why = f'⚠ общий поиск не позвался ({failed}) — ниже только местный индекс:'
    else:
        why = '⚠ общий поиск не видит докстрингов модулей — местный индекс добавляет первыми:'

    lines = [why]
    lines += [f"  {hit.get('name', ''):<{TOOL_FIND_PROJECT_WIDTH}} "
              f"{hit.get('summary') or '⚠ докстринг пуст'}" for hit in hits]

    if not hits and failed is not None:
        lines.append('  (местный индекс тоже молчит — искать нечем)')

    return '\n'.join(lines)


if __name__ == '__main__':
    # База одна не запускается: корней и входа у неё нет, они у класса проекта.
    print('ToolFindProject — база, ищи класс проекта (`tool_find_project_main(CaiFind)`); '
          'поиск без проекта — `python -m tool_.tool_find`', file=sys.stderr)
    raise SystemExit(2)
