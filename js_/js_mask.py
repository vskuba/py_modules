"""JS-текст без шума: строки, комментарии и регулярки гасятся, позиции остаются целыми.

    PYTHONPATH=py_modules python -c "from js_.js_mask import js_mask_text; \\
        print(js_mask_text(open('a.spec.js').read())[0])"

Нужно это затем, чтобы искать по коду, не натыкаясь на текст: `.skip` в строке (заголовок
теста, данные), в комментарии (выключенный год назад вызов) и в регулярке — не маркер, а
шум. Гаситель отдаёт тот же текст по длине, где вместо шума стоят пробелы, и отдельно
список комментариев: что было выключено и где.

## ⚠⚠ Свой, потому что чужой ест строки

`tests_guard_text` вычёркивает комментарии без JS-лексики: `//` внутри строки
(`url: 'https://…'`) для него начало комментария, и вместе с «комментарием» пропадает
остаток файла. `sql_split_masked` прикрывает кавычки, но это SQL: без шаблонных строк,
без литералов регулярок и без `/* */`. Отсюда этот файл: одна ответственность — развить
JS-текст так, чтобы по нему можно было считать скобки и слова.

## ⚠ Длина и номера строк сохраняются

Гасится содержимое, а не диапазон: символы заменяются пробелами (переносы остаются
переносами). Поэтому позиция находки в погашенном тексте — та же позиция в исходнике,
и адрес `файл:строка:колонка` берётся из исходника, а не пересчитывается.

## ⚠ Регулярка опознаётся по соседу, а не по синтаксису

`/…/` деление или начало литерала — решает последний значимый символ слева: после
значения это деление, после оператора или в начале строки — литерал. Ошибиться тут
безопасно: неверно принятая за литерал регулярка просто гасится, а деление — это пара
`a / b`, маркеров в нём нет.
"""

# Кавычки строковых литералов; шаблонная строка читается так же, `${}` внутрь не входим.
JS_MASK_QUOTES = ('"', "'", '`')
# После этих символов `/` — начало регулярки; после остальных — деление.
JS_MASK_BEFORE_REGEX = frozenset('(,=:[!&|?{};+-*%<>~^')


# ── публичный API модуля ──

def js_mask_text(text: str) -> tuple:
    """Погасить строки, комментарии и регулярки; позиции и длина текста целы.

    Args:
        text: содержимое JS-файла.

    Returns:
        tuple: (текст той же длины, где шум — пробелы; список комментариев
        `[{'at': позиция, 'text': содержимое}]` в порядке появления).
    """
    out = list(text)
    comments = []
    i, n = 0, len(text)
    last = ''

    while i < n:
        ch = text[i]
        if ch == '/' and text[i + 1:i + 2] in ('/', '*'):
            block = text[i + 1] == '*'
            stop = text.find('*/' if block else '\n', i + 2)
            stop = n if stop < 0 else stop + (2 if block else 0)
            comments.append({'at': i, 'text': text[i + 2:stop].strip('*/ \t\r')})
            _blank(out, i, stop)
            i = stop
            continue
        if ch in JS_MASK_QUOTES:
            stop = _literal_end(text, i)
            _blank(out, i + 1, stop - 1)
            last = '"'
            i = stop
            continue
        if ch == '/' and _regex_here(last):
            stop = _regex_end(text, i)
            _blank(out, i + 1, stop)
            i = stop
            continue
        if not ch.isspace():
            last = ch
        i += 1

    return ''.join(out), comments


# ── детали реализации ──

def _literal_end(text, i):
    """Конец литерала, открытого в `i`; закрывающая кавычка входит в диапазон."""
    quote, j, n = text[i], i + 1, len(text)
    while j < n:
        if text[j] == '\\':
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        if text[j] == '\n' and quote != '`':
            return j
        j += 1
    return n


def _regex_here(last):
    """Слэш после значения — деление; после оператора или в начале — начало регулярки."""
    return not last or last in JS_MASK_BEFORE_REGEX


def _regex_end(text, i):
    """Конец литерала регулярки: `/` вне класса `[...]`, в пределах строки."""
    stop = text.find('\n', i)
    stop = len(text) if stop < 0 else stop
    j, klass = i + 1, False
    while j < stop:
        ch = text[j]
        if ch == '\\':
            j += 2
            continue
        if klass and ch == ']':
            klass = False
        elif not klass and ch == '[':
            klass = True
        elif not klass and ch == '/':
            return j + 1
        j += 1
    return i + 1


def _blank(out, i, stop):
    """Выключить диапазон, оставив переносы: длина и номера строк должны остаться."""
    for j in range(i, stop):
        if out[j] != '\n':
            out[j] = ' '
