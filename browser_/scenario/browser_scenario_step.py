"""Одно действие шага над страницей.

Развилка по `action` вынесена из прогона отдельно, потому что растёт она отдельно:
новое умение сценария — это новая ветка здесь и строка в `BROWSER_SCENARIO_ACTIONS`,
а цикл прогона, трасса и работа с сессией при этом не меняются ни на строку.

**Всё идёт через `page.locator`.** Он строгий: два совпадения селектора — это
ошибка, а не «возьмём первое», — и сам ждёт появления элемента до таймаута.
Отдельный `wait_for` перед кликом поэтому не нужен и только удлиняет сценарий.
Строгость оставлена действиям над одним элементом: клик по двум кнопкам сразу и
правда бессмыслен. Действиям над списком (`wait_for`, `extract`) она мешает, и там
берётся `.first` или все совпадения разом. Одно исключение — клик в точку (`value`
«x,y»): элемент находится тем же строгим локатором, а бьёт уже `page.mouse` по
координатам — только так событие доходит до чужого кросс-доменного фрейма.

Состояние прогона (`state`) — это то, что живёт дольше одного шага и должно быть
снято вместе с прогоном: перехват сети и журнал консоли. Держит его прогон, здесь
оно только читается и пополняется.
"""

import asyncio
import time

from browser_.browser_console import (browser_console_rows, browser_console_start,
                                      browser_console_stop)
from browser_.browser_file import browser_file_download, browser_file_upload
from browser_.browser_read import browser_read_page
from browser_.scenario.browser_scenario import (BROWSER_SCENARIO_ATTR_MARK,
                                       BROWSER_SCENARIO_FIELDS_DEPTH,
                                       BrowserScenarioStep,
                                       browser_scenario_render)
from browser_.scenario.browser_scenario_net import (browser_scenario_net_dump,
                                           browser_scenario_net_start)
from browser_.scenario.browser_scenario_rows import browser_scenario_rows_collect
from browser_.browser_wait import (BROWSER_WAIT_QUIET_MS, browser_wait_dom_stable,
                                   browser_wait_text)
from cloudflare_.cloudflare import cloudflare_token_read, cloudflare_widget_click

# Набор текста посимвольно: 20 мс между клавишами. Мгновенный ввод не замечают
# поля с обработчиком на каждое нажатие — автодополнение, маска телефона.
BROWSER_SCENARIO_STEP_TYPE_DELAY_MS = 20

# Сколько знаков читаемого текста берёт `read_text`. Меньше, чем отдаёт
# `browser_read` по умолчанию: этот текст уезжает в журнал прогона, а там строка
# на двадцать тысяч знаков делает журнал нечитаемым для человека.
BROWSER_SCENARIO_STEP_READ_LIMIT = 8000

# Ожидание человека перед капчей (`wait_turnstile`).
#
# `grace` — сколько отвешиваем тихому прохождению: managed-раунд Turnstile чаще
# всего выдаёт токен сам, без всякого человека, за пару секунд. Кончился срок,
# поля пустые — значит вызов с чекбоксом, его решает только человек.
#
# ⚠ Оба предела живут в `value` шага, а не в `timeout_ms`: движок срезает
# `timeout_ms` до 45–120 секунд, а человеку на ввод нужно больше — бюджет
# считается wall clock'ом от начала шага и в `timeout` не упирается.
BROWSER_TURNSTILE_GRACE_MS = 15000
BROWSER_TURNSTILE_BUDGET_MS = 240000

# Чем опрашиваем поле в фазе grace (секунда — чаще бессмысленно: токен вписывает
# движок, а не страница) и как часто в фазе человека (реже — заметнее отставание
# от момента, когда человек кончил).
BROWSER_TURNSTILE_READ_MS = 1000
BROWSER_TURNSTILE_POLL_MS = 5000

# Раз в сколько циклов опроса держать тёплым sticky-выход. Редкие HEAD-запросы
# не дают NAT-у забыть маршрут прокси посреди минуты молчания; чаще — шуметь в
# чужую сеть без нужды.
BROWSER_TURNSTILE_WARM_EVERY = 3

# Единственный JS ожидания: HEAD на свой же адрес. Пустой ответ ничего на
# странице не меняет, а соединение с выходом держится живым.
BROWSER_TURNSTILE_WARM_JS = "fetch(location.href,{method:'HEAD'}).catch(()=>{})"


async def browser_scenario_step_apply(page, step: BrowserScenarioStep, values: dict,
                                      state: dict | None = None) -> str | list:
    """Выполняет действие шага. Возвращает то, что стоит показать в трассе.

    Список в ответе означает записи: прогон положит их в `extract` и замажет в них
    секреты. Строка — обычное значение шага.
    """
    action = step.action
    timeout = step.timeout_ms
    selector = browser_scenario_render(step.selector, values)
    value = browser_scenario_render(step.value, values)
    state = state if state is not None else {}

    if action == 'goto':
        await page.goto(browser_scenario_render(step.url, values),
                        wait_until='domcontentloaded', timeout=timeout)
        return page.url

    if action == 'click':
        point = _step_point(value)
        if point is None:
            await page.locator(selector).click(timeout=timeout)
            return ''

        # Клик в точку элемента, а не в его центр. Так добираются до того, у чего
        # нет доступных селекторов: чужой кросс-доменный iframe (виджет капчи),
        # canvas, слайдер. Событие идёт через `page.mouse` — такое же, как от мыши
        # человека, — и по hit-тесту попадает внутрь чужого фрейма, куда локатор
        # не дотягивается: за границу фрейма и в закрытую shadow-оболочку он не
        # заходит. Строгость та же, что у обычного клика: два совпадения — ошибка,
        # а не клик по первому попавшему.
        locator = page.locator(selector)
        viewport = page.viewport_size or {}
        x = y = 0.0
        for attempt in (0, 1):
            box = await locator.bounding_box(timeout=timeout)
            if box is not None:
                x, y = box['x'] + point[0], box['y'] + point[1]
                # Проверка по самой точке, не по верхнему краю элемента: поймано
                # на живом виджете — элемент касался вьюпорта краем, центр
                # проверки это пропускал, и событие уходило за нижний край окна
                # в никуда, без единой ошибки.
                if (x >= 0 and y >= 0 and x < viewport.get('width', 10 ** 9)
                        and y < viewport.get('height', 10 ** 9)):
                    await page.mouse.click(x, y)
                    return f'{round(x)},{round(y)}'
            # Точка за краем (элемент под сгибом или скрыт) — наводим в поле
            # зрения и меряем заново. Второй заход: здесь уже без поблажек.
            await locator.scroll_into_view_if_needed(timeout=timeout)
        if box is None:
            raise ValueError('click: у элемента нет координат — он скрыт?')
        raise ValueError(f'click: точка {point[0]},{point[1]} не попадает в вьюпорт '
                         'даже после прокрутки')

    if action == 'hover':
        # Наведение, а не клик: подменю и подсказки открываются по `mouseover`, и
        # без этого шага клик по пункту падает раньше, чем пункт появится.
        await page.locator(selector).hover(timeout=timeout)
        return ''

    if action == 'fill':
        await page.locator(selector).fill(value, timeout=timeout)
        return ''

    if action == 'type':
        locator = page.locator(selector)
        await locator.click(timeout=timeout)
        await locator.press_sequentially(value, delay=BROWSER_SCENARIO_STEP_TYPE_DELAY_MS,
                                         timeout=timeout)
        return ''

    if action == 'press':
        key = browser_scenario_render(step.key, values)
        if selector:
            await page.locator(selector).press(key, timeout=timeout)
        else:
            await page.keyboard.press(key)
        return ''

    if action == 'select':
        chosen = await page.locator(selector).select_option(value, timeout=timeout)
        return ', '.join(chosen)

    if action == 'wait_for':
        # `.first` по той же причине, что и в extract: ждут обычно появления списка,
        # а селектор списка совпадает со всеми его строками сразу. Строгий режим
        # Playwright счёл бы это ошибкой — «resolved to 70 elements» вместо ожидания.
        await page.locator(selector).first.wait_for(state='visible', timeout=timeout)
        return ''

    if action == 'wait_url':
        # Шаблон в стиле glob: `**/admin` совпадёт с любым хостом и портом.
        await page.wait_for_url(browser_scenario_render(step.url, values), timeout=timeout)
        return page.url

    if action == 'wait_ms':
        await page.wait_for_timeout(min(int(value), timeout))
        return ''

    if action == 'wait_stable':
        # ⚠ Не дождаться покоя — не сбой шага. Страница с анимацией или бегущими
        # часами не успокоится никогда, и падать на ней значило бы запретить
        # сценарии на половине сайтов. В трассе остаётся, чем кончилось ожидание.
        quiet = int(value) if value.strip().isdigit() else BROWSER_WAIT_QUIET_MS
        result = await browser_wait_dom_stable(page, quiet_ms=quiet, timeout_ms=timeout)
        if result['calm']:
            return f'покой через {result["waited_ms"]} мс, изменений {result["mutations"]}'
        return f'не успокоилась за {result["waited_ms"]} мс, изменений {result["mutations"]}'

    if action == 'wait_text':
        await browser_wait_text(page, value, selector=selector, timeout_ms=timeout)
        return value

    if action == 'wait_turnstile':
        return await _step_wait_turnstile(page, selector, value)

    if action == 'scroll':
        await page.mouse.wheel(0, int(value))
        return ''

    if action == 'upload':
        result = await browser_file_upload(page, selector, value, timeout_ms=timeout)
        return ', '.join(result['files'])

    if action == 'download':
        # Путь, а не имя: файл лежит в контейнере браузера, и следующему шагу (или
        # вызывающему) нужен именно путь, чтобы его забрать.
        result = await browser_file_download(page, selector, timeout_ms=timeout)
        return f'{result["path"]} ({result["size"]} байт)'

    if action == 'read_text':
        result = await browser_read_page(page, selector or 'body',
                                         limit=BROWSER_SCENARIO_STEP_READ_LIMIT)
        if result['error']:
            raise RuntimeError(f'текст страницы не прочитался: {result["error"]}')
        return result['text']

    if action == 'extract':
        # Все совпадения, а не первое: собирают обычно список — строки таблицы,
        # пункты меню, карточки. По одному селектору строк несколько, и `inner_text`
        # на них падает строгим режимом Playwright вместо того, чтобы отдать список.
        # Ждать приходится отдельно: `all_inner_texts` не ждёт ничего и на ещё не
        # отрисованном списке молча вернул бы пусто.
        await page.locator(selector).first.wait_for(timeout=timeout)

        # `@src` в значении — снять атрибут, а не текст. Без этого адрес картинки
        # не достать: у `<img>` текста нет, и extract вернул бы пустоту.
        #
        # `@value` — особый случай: читаем свойство, а не атрибут. У поля, заполненного
        # скриптом, атрибута в разметке нет вовсе, и `getAttribute` возвращает пусто,
        # хотя значение на экране видно (`browser_scenario_rows`, та же развилка).
        if value.startswith(BROWSER_SCENARIO_ATTR_MARK):
            name = value[len(BROWSER_SCENARIO_ATTR_MARK):].strip()
            found = await page.locator(selector).evaluate_all(
                '(els, name) => els.map(e => (name === "value" ? (e.value ?? "")'
                '                                              : (e.getAttribute(name) || "")))',
                name)

            return '\n'.join(item.strip() for item in found if item and item.strip())

        texts = [text.strip() for text in await page.locator(selector).all_inner_texts()]

        return '\n'.join(text for text in texts if text)

    if action == 'extract_rows':
        return await browser_scenario_rows_collect(page.locator(selector), step.fields,
                                                   timeout, BROWSER_SCENARIO_FIELDS_DEPTH)

    if action == 'net_watch':
        if state.get('net') is None:
            return 'перехват недоступен'
        return browser_scenario_net_start(page, state['net'], value)

    if action == 'net_dump':
        # Список — значит записи: прогон положит их в `extract` и **замажет
        # секреты**. Это не побочный выигрыш, а условие: в теле запроса входа
        # лежит пароль, и открытым текстом ему в базе места нет.
        return browser_scenario_net_dump(state.get('net'), value)

    if action == 'console_watch':
        # ⚠ Прежний журнал снимаем: второй `console_watch` — это «слушай заново».
        # Иначе на странице повисли бы два набора слушателей, и каждое сообщение
        # записалось бы дважды.
        browser_console_stop(state.get('console'))
        state['console'] = browser_console_start(page, text_filter=value)
        return f'слушаю консоль «{value}»' if value else 'слушаю консоль'

    if action == 'console_dump':
        return browser_console_rows(state.get('console'), text_filter=value)

    if action == 'assert_text':
        text = (await page.locator(selector).inner_text(timeout=timeout)).strip()
        if value not in text:
            raise AssertionError(f'ожидалось «{value}», на странице «{text[:200]}»')
        return text

    raise ValueError(f'неизвестное действие: {action}')


def _step_point(value: str):
    """Точка «x,y» внутри элемента для клика; пусто — None, клик по центру.

    Пиксели от левого верхнего угла элемента. Знак любой: у виджета капчи чекбокс
    стоит левее центра, у слайдера ручка гуляет по ширине — запрещать отрицательные
    означало бы запрещать их, а запрещать нужно только попадание мимо вьюпорта,
    это проверяется уже по факту координат.
    """
    value = value.strip()
    if not value:
        return None
    try:
        x, _, y = value.partition(',')
        return int(x), int(y)
    except ValueError:
        raise ValueError(f'click: ждал точку «x,y» в пикселях, получил «{value}»') from None


async def _step_wait_turnstile(page, selector: str, value: str) -> str:
    """Дождаться токен капчи: сначала тихого прохождения, не вышло — человека.

    Две фазы, счёт wall clock'ом от начала шага; `timeout_ms` нарочно ни при
    чём — движок режет его до 45–120 с, а бюджет жизни шага лежит в `value`:

    * **grace** — поле токена опрашивается секунду за секундой: managed-раунд
      часто проходит сам;
    * **фаза человека** — grace кончился полем пустым: в трассе шага — «нужен
      человек», по виджету бьётся мышь (вдруг чекбокс и ждал нажатия), дальше
      поле меряется раз в 5 с до конца бюджета. Раз в третий цикл страница
      трогает свой же адрес HEAD-запросом: на длинном молчании sticky-выход
      остывает, и токен, выданный человеком, приехал бы с другого адреса —
      ровно тот отказ, из-за которого капча и вспыхнула.

    Кончился бюджет, поля пусты — `TimeoutError('капча: человек не успел')`:
    прогон встанет на этом шаге с этой строкой в трассе, и по ней будет видно,
    что сценарий не сломан, а ждал и не дождался.

    ⚠ Признак — **непустое** поле. `cloudflare_` считает годным токен длиннее
    60 знаков; здесь мы не судим раунд, а констатируем, что поле кто-то вписал,
    — и вписанное старое поле тоже признак: шаг стоял после него, больше ждать
    нечего.
    """
    grace_ms, budget_ms = _turnstile_limits(value)
    started = time.monotonic()

    token = await _turnstile_token(page, selector)
    while not token and time.monotonic() - started < grace_ms / 1000:
        await asyncio.sleep(BROWSER_TURNSTILE_READ_MS / 1000)
        token = await _turnstile_token(page, selector)

    note = ''
    if not token:
        note = 'нужен человек'
        try:
            # Один честный клик мышью: доверенное событие, которого хочет виджет
            # (`cloudflare_widget_click`); нет виджета — False, и это не беда.
            await cloudflare_widget_click(page)
        except Exception:
            pass

        cycle = 0
        while not token and time.monotonic() - started < budget_ms / 1000:
            await asyncio.sleep(BROWSER_TURNSTILE_POLL_MS / 1000)
            cycle += 1
            if cycle % BROWSER_TURNSTILE_WARM_EVERY == 0:
                try:
                    await page.evaluate(BROWSER_TURNSTILE_WARM_JS)
                except Exception:
                    pass
            token = await _turnstile_token(page, selector)

    if not token:
        raise TimeoutError('капча: человек не успел')

    waited = round(time.monotonic() - started)
    return f'токен через {waited} с' if not note else f'{note}, токен через {waited} с'


async def _turnstile_token(page, selector: str) -> str:
    """Поле токена на странице: сперва по `selector` шага, потом штатное поле.

    Поле ответа — почти всегда `input[name*="cf-turnstile-response"]`, и его
    знает `cloudflare_token_read`; `selector` шага нужен для площадок, которые
    переименовали поле или держат дубликата два — там первым меряется он.
    Оба чтения — в тишину: шаг переживает страницу без капчи вовсе, где ни
    локатора, ни штатного поля нет.
    """
    if selector:
        try:
            token = (await page.locator(selector).first.input_value(timeout=2000) or '').strip()
            if token:
                return token
        except Exception:
            pass

    try:
        return (await cloudflare_token_read(page) or '').strip()
    except Exception:
        return ''


def _turnstile_limits(value: str) -> tuple[int, int]:
    """`value` шага «grace_ms,budget_ms» → пару чисел; пусто и мусор — умолчания.

    Разбор нарочно не привередничает: шаг мог приехать из редактора с хвостовой
    запятой, с пробелами и с одним числом вместо двух. Число без пары — всегда
    grace, бюджет тогда остаётся прежним. Бюджет никогда не короче
    grace: иначе фаза человека не наступала бы вовсе, а шаг молча
    превращался бы в обычное ожидание поля.
    """
    parts = [part.strip() for part in str(value or '').split(',')]
    grace = _turnstile_ms(parts[0], BROWSER_TURNSTILE_GRACE_MS)
    budget = (_turnstile_ms(parts[1], BROWSER_TURNSTILE_BUDGET_MS) if len(parts) > 1
              else BROWSER_TURNSTILE_BUDGET_MS)

    return grace, max(budget, grace)


def _turnstile_ms(text: str, default: int) -> int:
    """Одно число миллисекунд из строки; не число — молча своё умолчание."""
    return int(text) if text.isdigit() else default
