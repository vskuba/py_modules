"""Google Meet из своего Chrome: войти беззвучно, включить субтитры, читать их в файл, писать в чат.

Участие «ступени 1»: микрофон и камера выключены, звука нет. Слушаем субтитры Meet —
они приходят в странице растущими блоками «говорящий + текст», и один и тот же блок
в снимках повторяется много раз, пока фраза дописывается. `browser_meet_merge` сводит
снимки в расшифровку: растущий блок того же говорящего заменяет прежний, новый — добавляется.

⚠ **Селекторы Meet не документированы и меняются** — разведка на живой встрече:
`python -m browser_.browser_meet dump <url>` сохраняет HTML области субтитров, по нему
правятся `BROWSER_MEET_JS_ROWS` и кнопки входа. Субтитры Meet ошибаются в терминах и
акцентах; точнее — собственная расшифровка звука (ступень 2, здесь не сделана).

⚠ **Этика и правила:** присутствие ИИ-помощника на встрече с клиентом — только с его
ведома. Скрытая запись может нарушать правила площадки и закон.

Запуск (Chrome уже поднят с `--remote-debugging-port=9223`, вход в Google выполнен):

    PYTHONPATH=. python3 -m browser_.browser_meet listen <url> --out meet.txt --minutes 30
    PYTHONPATH=. python3 -m browser_.browser_meet say <url> "текст в чат"
"""
import argparse
import sys
import time

BROWSER_MEET_CDP = 'http://127.0.0.1:9223'

# Блоки субтитров: Meet кладёт область с aria-label «Captions»/«Субтитры»; в ней каждый
# говорящий — отдельный блок, внутри имя и текст. Структура внутри не гарантирована,
# поэтому берём строки блока: первая — имя, остальные — текст.
BROWSER_MEET_JS_ROWS = """() => {
  const region = document.querySelector(
    '[role="region"][aria-label*="aption"], [role="region"][aria-label*="убтитр"]');
  if (!region) return null;
  const rows = [];
  for (const block of region.children) {
    const lines = (block.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
    if (lines.length >= 2) rows.push([lines[0], lines.slice(1).join(' ')]);
    else if (lines.length === 1) rows.push(['', lines[0]]);
  }
  return rows;
}"""


def browser_meet_merge(transcript: list, rows: list) -> list:
    """
    Свести снимок субтитров в расшифровку.

    Args:
        transcript: накопленное, `[[говорящий, текст], …]`; меняется на месте.
        rows: текущий снимок, `[[говорящий, текст], …]` в порядке на экране.

    Returns:
        list: новые и изменённые записи `[(говорящий, текст)]` — то, что стоит показать.
        Блок того же говорящего, текст которого вырос (или перефразирован Meet'ом
        в конце фразы), заменяет последнюю запись, а не дублирует её.
    """
    changed = []
    for speaker, text in rows:
        text = text.strip()
        if not text:
            continue
        last = transcript[-1] if transcript else None
        if last and last[0] == speaker and (text.startswith(last[1]) or last[1].startswith(text)
                                            or _close(last[1], text)):
            if text != last[1] and len(text) >= len(last[1]):
                last[1] = text
                changed.append((speaker, text))
        elif not any(r[0] == speaker and r[1] == text for r in transcript[-5:]):
            transcript.append([speaker, text])
            changed.append((speaker, text))
    return changed


def _close(old: str, new: str) -> bool:
    """Meet правит конец фразы: считаем тем же блоком, если начало (80%) совпало."""
    n = int(min(len(old), len(new)) * 0.8)
    return n >= 12 and old[:n] == new[:n]


def browser_meet_format(transcript: list) -> str:
    """Расшифровка текстом: «Имя: фраза» по строке."""
    return '\n'.join(f'{s or "?"}: {t}' for s, t in transcript) + '\n'


def _page(browser, url: str):
    code = url.rstrip('/').rsplit('/', 1)[-1].split('?')[0]
    for page in browser.contexts[0].pages:
        if code and code in page.url:
            return page
    page = browser.contexts[0].new_page()
    page.goto(url, wait_until='domcontentloaded')
    return page


def _click_any(page, texts: list, timeout: int = 4000) -> str:
    for text in texts:
        button = page.locator(f'button:has-text("{text}")').first
        try:
            button.wait_for(state='visible', timeout=timeout)
            button.click()
            return text
        except Exception:
            continue
    return ''


def browser_meet_join(page, name: str = '') -> str:
    """
    Войти в звонок беззвучно: микрофон и камера выключены, субтитры включены.

    Ищут словами: войти в google meet и включить субтитры; зайти в встречу с
    выключенным микрофоном; подключиться к chrome по cdp и войти в meet.

    Returns:
        str: что нажато для входа — «Join now» / «Ask to join» и аналоги; пусто, если
        кнопки не нашлись (тогда вход нужно доделать руками).
    """
    page.bring_to_front()
    page.wait_for_timeout(3000)
    name_input = page.locator('input[aria-label*="name" i], input[placeholder*="name" i]').first
    if name and name_input.count() and name_input.is_visible():
        name_input.fill(name)
    for device in ('mic', 'cam'):
        browser_meet_off(page, device)
    joined = _click_any(page, ['Join now', 'Ask to join', 'Приєднатися', 'Попросити',
                               'Присоединиться', 'Попросить'])
    page.wait_for_timeout(4000)
    browser_meet_captions(page)
    return joined


# Подпись кнопки, пока устройство ВКЛЮЧЕНО, начинается с глагола «выключить».
BROWSER_MEET_ON_PREFIX = ('turn off', 'вимкнути', 'выключить', 'отключить')


BROWSER_MEET_DEVICE_WORDS = {'mic': ('мікрофон', 'микрофон', 'microphone'),
                             'cam': ('камеру', 'камеру', 'camera')}


def browser_meet_off(page, device: str) -> bool:
    """
    Выключить микрофон (`'mic'`) или камеру (`'cam'`), только если они включены.

    ⚠ Клавиши Meet (`Ctrl+D`, `Ctrl+E`) — переключатели: вслепую нажатая `Ctrl+E` на
    выключенной камере её ВКЛЮЧИТ. Поэтому смотрим на подпись кнопки, которая меняется
    вместе с состоянием («Вимкнути мікрофон» — включён, «Увімкнути» — выключен).
    ⚠ Подсказка `(ctrl + d)` в подписи видна только при наведении — искать по ней нельзя.

    Returns:
        bool: True — выключили сейчас; False — уже было выключено или кнопки нет.
    """
    for button in page.locator('button[aria-label]').all():
        label = (button.get_attribute('aria-label') or '').lower()
        if any(w in label for w in BROWSER_MEET_DEVICE_WORDS[device]) and label.startswith(
                BROWSER_MEET_ON_PREFIX):
            button.click()
            return True
    return False


def browser_meet_captions(page) -> bool:
    """Включить субтитры, если область субтитров ещё не видна. True — они на экране."""
    if page.evaluate(BROWSER_MEET_JS_ROWS) is not None:
        return True
    for label in ('Увімкнути субтитри', 'Turn on captions', 'Включить субтитры'):
        button = page.locator(f'button[aria-label*="{label}"]').first
        if button.count():
            button.click()
            page.wait_for_timeout(2000)
            break
    return page.evaluate(BROWSER_MEET_JS_ROWS) is not None


def browser_meet_listen(page, out: str, minutes: float = 30, poll: float = 1.0) -> list:
    """
    Читать субтитры в файл `out`, пока не кончится время или звонок.

    Ищут словами: расшифровка встречи google meet; прочитать субтитры разговора в
    файл.

    Returns:
        list: расшифровка `[[говорящий, текст], …]`. Файл переписывается целиком при
        каждом изменении, так что его можно читать, пока встреча идёт.
    """
    transcript, end = [], time.time() + minutes * 60
    while time.time() < end:
        rows = page.evaluate(BROWSER_MEET_JS_ROWS)
        if rows and browser_meet_merge(transcript, rows):
            with open(out, 'w', encoding='utf-8') as f:
                f.write(browser_meet_format(transcript))
        if 'meet.google.com' not in page.url or page.locator('text=You left the meeting').count():
            break
        time.sleep(poll)
    return transcript


def browser_meet_say(page, text: str) -> bool:
    """Написать в чат встречи. False — чат или поле не нашлись."""
    box = page.locator('textarea[aria-label*="message" i], textarea[placeholder*="message" i]').first
    if not box.count():
        page.keyboard.press('Control+Alt+c')  # открыть чат
        page.wait_for_timeout(1500)
    if not box.count():
        return False
    box.fill(text)
    page.keyboard.press('Enter')
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('action', choices=['join', 'listen', 'say', 'dump'])
    ap.add_argument('url')
    ap.add_argument('text', nargs='?', default='')
    ap.add_argument('--out', default='meet.txt')
    ap.add_argument('--minutes', type=float, default=30)
    ap.add_argument('--name', default='')
    ap.add_argument('--cdp', default=BROWSER_MEET_CDP)
    args = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(args.cdp, timeout=20000)
        try:
            page = _page(browser, args.url)
            page.set_default_timeout(8000)
            if args.action == 'join':
                print('вход:', browser_meet_join(page, args.name) or 'кнопка не найдена')
            elif args.action == 'listen':
                print('вход:', browser_meet_join(page, args.name) or 'кнопка не найдена', file=sys.stderr)
                t = browser_meet_listen(page, args.out, args.minutes)
                print(f'записей: {len(t)} → {args.out}')
            elif args.action == 'say':
                print('отправлено' if browser_meet_say(page, args.text) else 'чат не найден')
            else:
                html = page.evaluate("() => (document.querySelector('[role=\"region\"][aria-label*=\"aption\"], "
                                     "[role=\"region\"][aria-label*=\"убтитр\"]') || document.body).outerHTML")
                open(args.out, 'w', encoding='utf-8').write(html)
                print(f'HTML субтитров → {args.out} ({len(html)} знаков)')
        finally:
            browser.close()


if __name__ == '__main__':
    main()
