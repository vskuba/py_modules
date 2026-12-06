"""Тесты `translate_falsefriend`: словарь, поиск по тексту и файлам, однозначные правки, CLI — офлайн.

Встроенный словарь проверяется только на целость и компилируемость; сам поиск идёт по правилам
из tmp — чтобы тесты не расходились с эволюцией `translate_falsefriend_ru_uk.json`. Разметка
HTML видна через `text_grammar_blocks` (узлы, атрибуты, литералы JS); живого LanguageTool нет.
"""
import json

import pytest

from translate_.translate_falsefriend import (main, translate_falsefriend_fixes, translate_falsefriend_rules,
                                             translate_falsefriend_scan, translate_falsefriend_scan_text)


# ————— словарь правил —————

def test_builtin_dictionary_loads_and_compiles():
    """Встроенный ru→uk словарь читается: у каждого правила своя регулярка и объяснение, `to` или `hint`."""
    rules = translate_falsefriend_rules()
    assert len(rules) > 10
    assert all(r['_re'].pattern == r['re'] and r['why'] for r in rules)
    assert all(r.get('hint') for r in rules if not r.get('to')), 'правло без однозначной правки обязано дать подсказку'


def test_rules_from_file_carry_compiled_regex_in_order(tmp_path):
    """Свой словарь JSON: к каждому правилу подвешена скомпилированная `_re`, порядок строк сохранён."""
    path = _rules_file(tmp_path, {'re': 'правило листа', 'why': 'лист = письмо', 'to': 'Правило аркуша'},
                       {'re': '\\bочки\\b', 'why': 'окуляри', 'to': None, 'hint': 'окуляри'})
    rules = translate_falsefriend_rules(str(path))
    assert [r['why'] for r in rules] == ['лист = письмо', 'окуляри']
    assert rules[1]['_re'].search('тут очки тут') and not rules[1]['_re'].search('очкамі')


def test_broken_regex_rejected_with_rule_number(tmp_path):
    """Битая регулярка — отказ с номером правила, а не молчаливый пропуск половины словаря."""
    path = _rules_file(tmp_path, {'re': 'ок', 'why': 'w'}, {'re': '\\d{2,1}', 'why': 'битая'})
    with pytest.raises(ValueError, match=r'правило #1 \(.*min repeat') as e:
        translate_falsefriend_rules(str(path))
    assert '\\d{2,1}' in str(e.value)


# ————— поиск по тексту —————

def test_scan_text_reports_word_explanation_and_place(tmp_path):
    """Находка: само совпадение, `why`, `to` правила, файл и строка, откуда нашли."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_arkush()))
    [f] = translate_falsefriend_scan_text('новое правило листа', rules, line=42, file='page.html')
    assert (f['file'], f['line'], f['word'], f['to']) == ('page.html', 42, 'правило листа', 'Правило аркуша')
    assert f['why'] == 'лист = письмо' and f['hint'] == ''


def test_scan_text_context_is_fifty_chars_each_side(tmp_path):
    """Контекст — по 50 знаков слева и справа, обведённые в ⟦…⟧: ровно то, что читает человек."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_arkush()))
    text = 'х' * 60 + 'правило листа' + 'х' * 60
    [f] = translate_falsefriend_scan_text(text, rules)
    assert f['context'] == 'х' * 50 + '⟦правило листа⟧' + 'х' * 50
    # Совпадение в конце текста — правого хвоста нет, маркер на месте.
    [tail] = translate_falsefriend_scan_text('правило листа', rules)
    assert tail['context'] == '⟦правило листа⟧'


def test_scan_text_returns_every_occurrence_of_rule(tmp_path):
    """finditer, а не search: оба вхождения правила в одной строке — две находки."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_svarka()))
    found = translate_falsefriend_scan_text('сварка была, сварка прошла', rules)
    assert [f['word'] for f in found] == ['сварка', 'сварка']


def test_scan_text_hint_rule_has_no_replacement(tmp_path):
    """`to: null` — находка только с подсказкой: решение за читающим, правки авто не будет."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_svarka()))
    [f] = translate_falsefriend_scan_text('це сварка, а не зварювання', rules)
    assert f['to'] is None and f['hint'] == 'зварювання'


def test_scan_text_clean_text_yields_nothing(tmp_path):
    """Чистый текст — пустой список, а не находка с пустым словом."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_svarka(), _rule_arkush()))
    assert translate_falsefriend_scan_text('зварювання та правило аркуша', rules) == []


# ————— поиск по файлам —————

def test_scan_plain_file_is_one_block_from_first_line(tmp_path):
    """Не-HTML: весь файл один блок строки 1, находится каждое вхождение по всем строкам."""
    file = tmp_path / 'page.txt'
    file.write_text('тут сварка була\nа тут сварка пройшла\n', encoding='utf-8')
    found = translate_falsefriend_scan(str(file), translate_falsefriend_rules(_rules_file(tmp_path, _rule_svarka())))
    assert len(found) == 2
    assert all(f['file'] == str(file) and f['line'] == 1 for f in found)


def test_scan_without_rules_takes_builtin_dictionary(tmp_path):
    """`rules=None` — встроенный словарь: файл проверяется без явного `--rules`."""
    file = tmp_path / 'page.txt'
    file.write_text('Це контактне обличчя банку.\n', encoding='utf-8')
    [f] = translate_falsefriend_scan(str(file))
    assert f['to'] == 'контактна особа' and f['file'] == str(file)


def test_scan_html_sees_nodes_attrs_and_js_but_not_style(tmp_path):
    """HTML: узел, атрибут title и литерал JS видны, содержимое <style> — нет; строки — из файла."""
    file = tmp_path / 'index.html'
    file.write_text('<!doctype html>\n<html>\n<head><title>Контактне обличчя банку</title></head>\n'
                    '<body>\n<div title="ще контактне обличчя тут">обычный текст</div>\n'
                    '<style>.a::before { content: "контактне обличчя" }</style>\n'
                    '<script>var t = "локаль контактне обличчя";</script>\n</body>\n</html>\n', encoding='utf-8')
    found = translate_falsefriend_scan(str(file), translate_falsefriend_rules(
        _rules_file(tmp_path, {'re': '[Кк]онтактне обличчя', 'why': 'обличчя = лицо', 'to': 'контактна особа'})))
    assert sorted(f['line'] for f in found) == [3, 5, 7], [f['context'] for f in found]
    assert all(f['to'] == 'контактна особа' and f['file'] == str(file) for f in found)


def test_rule_is_case_sensitive_so_class_needed(tmp_path):
    """Регистр в правиле значим: без `[Кк]` в регулярке заглавное начало строки не находится."""
    rules = translate_falsefriend_rules(_rules_file(
        tmp_path, {'re': 'контактне обличчя', 'why': 'обличчя = лицо', 'to': 'контактна особа'}))
    assert translate_falsefriend_scan_text('Контактне обличчя банку', rules) == []
    assert len(translate_falsefriend_scan_text('тут контактне обличчя тут', rules)) == 1


# ————— однозначные правки —————

def test_fixes_keeps_only_unambiguous_and_dedups_by_word():
    """В правки идут только правила с `to`; одно слово — одна правка, порядок — как в находках."""
    found = [{'word': 'очки', 'to': 'окуляри', 'why': 'w'},
             {'word': 'очки', 'to': 'окуляри', 'why': 'w'},
             {'word': 'Пан Собака', 'to': 'пан собака', 'why': 'особа'},
             {'word': 'сварка', 'to': None, 'why': 'hinted'}]
    assert translate_falsefriend_fixes(found) == [
        {'from': 'очки', 'to': 'окуляри', 'why': 'w'},
        {'from': 'Пан Собака', 'to': 'Пан собака', 'why': 'особа'}]


def test_fixes_capital_word_gets_capital_replacement():
    """Начало предложения: «Очки» → «Окуляри», строчная замена поднимается по образцу слова."""
    [fix] = translate_falsefriend_fixes([{'word': 'Очки', 'to': 'окуляри', 'why': 'w'}])
    assert fix['to'] == 'Окуляри'


@pytest.mark.xfail(strict=True, reason='BUG: translate_falsefriend_fixes приводит регистр только вверх '
                                       '(слово с заглавной → замена с заглавной); обратного понижения нет, '
                                       'поэтому правило вида "[Пп]равило листа" → "Правило аркуша" в середине '
                                       'строки даёт «новое Правило аркуша» — правка портит регистр')
def test_fixes_lowercase_word_keeps_lowercase_replacement():
    """«…новое правило листа…» в середине строки: замена обязана остаться строчной."""
    found = translate_falsefriend_scan_text('и нове правило листа далі', translate_falsefriend_rules())
    [fix] = translate_falsefriend_fixes(found)
    assert fix['to'] == 'правило аркуша'


# ————— CLI —————

def test_main_scan_text_prints_and_writes_json_and_fixes(tmp_path, capsys):
    """CLI `scan --text`: печатает находки с контекстом, `--json` — все находки, `--fixes` — только однозначные."""
    rules, j, fx = (_rules_file(tmp_path, _rule_svarka(), {'re': '\\bочки\\b', 'why': 'окуляри', 'to': 'окуляри'}),
                    tmp_path / 'found.json', tmp_path / 'fixes.json')
    rc = main(['scan', '--text', 'сварка була і очки блискітливі', '--rules', str(rules),
               '--json', str(j), '--fixes', str(fx)])
    out = capsys.readouterr().out
    assert rc == 0 and 'находок 2, из них однозначных правок 1' in out
    assert '⟦сварка⟧' in out and '(подсказка: зварювання)' in out and '→ окуляри' in out
    assert len(json.loads(j.read_text(encoding='utf-8'))) == 2
    assert json.loads(fx.read_text(encoding='utf-8')) == [{'from': 'очки', 'to': 'окуляри', 'why': 'окуляри'}]


def test_main_scan_file_reports_place_in_file(tmp_path, capsys):
    """CLI `scan <файл>`: находка названа адресом `файл:строка`, счётчик внизу."""
    file = tmp_path / 'index.html'
    file.write_text('<html>\n<body>\n<div>тут контактне обличчя банку</div>\n</body>\n</html>\n', encoding='utf-8')
    rc = main(['scan', str(file), '--rules', str(_rules_file(
        tmp_path, {'re': 'контактне обличчя', 'why': 'обличчя = лицо', 'to': 'контактна особа'}))])
    out = capsys.readouterr().out
    assert rc == 0 and f'{file}:3:' in out and 'находок 1, из них однозначных правок 1' in out


def test_main_scan_without_files_or_text_reports_zero(tmp_path, capsys):
    """Ни файла, ни `--text` — пустой отчёт с нулём, а не падение на пустом списке."""
    rc = main(['scan', '--rules', str(_rules_file(tmp_path, _rule_svarka()))])
    assert rc == 0 and 'находок 0' in capsys.readouterr().out


# ————— подставные —————


def _rule_arkush():
    return {'re': '[Пп]равило листа', 'why': 'лист = письмо', 'to': 'Правило аркуша'}


def _rule_svarka():
    return {'re': '\\bсварк(?:а|и|у|ою)\\b', 'why': 'сварка (укр.) = ссора', 'to': None, 'hint': 'зварювання'}


def _rules_file(tmp_path, *rules):
    """Словарь правил во временном файле — свой, чтобы тесты не зависели от живого JSON."""
    path = tmp_path / 'rules.json'
    path.write_text(json.dumps(list(rules), ensure_ascii=False), encoding='utf-8')
    return path
