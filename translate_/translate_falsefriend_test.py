"""Тесты `translate_falsefriend`: словарь, поиск по тексту и файлам, однозначные правки, CLI — офлайн.

Встроенный словарь проверяется только на целость и компилируемость; сам поиск тестируется на
своих правилах из tmp — чтобы тесты не расходились с эволюцией `translate_falsefriend_ru_uk.json`.
HTML-поиск опирается на `text_grammar_blocks` (узлы, атрибуты, литералы JS) — живого LanguageTool нет."""
import json

import pytest

from translate_.translate_falsefriend import (main, translate_falsefriend_fixes, translate_falsefriend_rules,
                                             translate_falsefriend_scan, translate_falsefriend_scan_text)


# ————— правила —————

def test_default_dictionary_loads_and_compiles():
    """Встроенный ru→uk словарь читается, регулярки компилируются, у каждого правила есть объяснение."""
    rules = translate_falsefriend_rules()
    assert len(rules) > 10
    assert all('_re' in r and r['why'] and 're' in r for r in rules)


def test_rules_from_file_get_compiled_regex(tmp_path):
    """Свой словарь JSON: к каждому правилу подвешена скомпилированная `_re`, порядок сохранён."""
    path = _rules_file(tmp_path, {'re': 'правило листа', 'why': 'лист = письмо', 'to': 'Правило аркуша'},
                       {'re': '\\bочки\\b', 'why': 'окуляри', 'to': None, 'hint': 'окуляри'})
    rules = translate_falsefriend_rules(str(path))
    assert [r['why'] for r in rules] == ['лист = письмо', 'окуляри']
    assert rules[1]['_re'].search('тут очки тут')


def test_broken_regex_is_rejected_with_rule_number(tmp_path):
    """Битая регулярка — отказ с номером правила, а не молчаливый пропуск."""
    path = _rules_file(tmp_path, {'re': 'ок', 'why': 'w', 'to': None},
                       {'re': '\\d{2,1}', 'why': 'битая', 'to': None})
    with pytest.raises(ValueError, match='#1'):
        translate_falsefriend_rules(str(path))


# ————— поиск по тексту —————

def test_scan_text_marks_finding_and_carries_fields(tmp_path):
    """Находка: слово, объяснение, `to`/`hint`, файл и строкаcaller'а, контекст с ⟦…⟧ (50 знаков по краям)."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path, _rule_arkush()))
    [f] = translate_falsefriend_scan_text('префикс ' * 20 + 'правило листа', rules, line=42, file='page.html')
    assert (f['file'], f['line'], f['word'], f['to']) == ('page.html', 42, 'правило листа', 'Правило аркуша')
    assert f['hint'] == '' and f['why'] == 'лист = письмо'
    assert '⟦правило листа⟧' in f['context']
    assert f['context'].endswith('⟧')                      # совпадение в конце — хвоста нет
    assert len(f['context'].split('⟦')[0]) <= 51            # слева не больше 50 знаков + сам маркер


def test_scan_text_returns_every_occurrence_and_hint_rule(tmp_path):
    """finditer — все вхождения; правило с `to: null` отдаёт подсказку и None в `to`."""
    rules = translate_falsefriend_rules(_rules_file(tmp_path,
                                                    {'re': '\\bсварка\\b', 'why': 'ссора', 'to': None,
                                                     'hint': 'зварювання'}))
    found = translate_falsefriend_scan_text('сварка была, сварка прошла', rules)
    assert len(found) == 2
    assert all(f['to'] is None and f['hint'] == 'зварювання' for f in found)


# ————— поиск по файлам —————

def test_scan_plain_file_takes_whole_text_as_one_block(tmp_path):
    """Не-HTML — весь файл один блок строки 1; находки со всех строк текста."""
    file = tmp_path / 'page.txt'
    file.write_text('тут сварка была\nа тут сварка прошла\n', encoding='utf-8')
    found = translate_falsefriend_scan(str(file), translate_falsefriend_rules(_rules_file(tmp_path, {'re': '\\bсварка\\b', 'why': 'ссора', 'to': None, 'hint': 'х'})))
    assert len(found) == 2 and all(f['file'] == str(file) and f['line'] == 1 for f in found)


def test_scan_html_sees_nodes_attrs_and_js_but_not_style(tmp_path):
    """HTML: узел, атрибут title и литерал JS видны, содержимое <style> — нет."""
    file = tmp_path / 'index.html'
    file.write_text('<!doctype html>\n<html>\n<head><title>Контактне обличчя банку</title></head>\n'
                    '<body>\n<div title="ще контактне обличчя тут">обычный текст</div>\n'
                    '<style>.a::before { content: "контактне обличчя" }</style>\n'
                    '<script>var t = "локаль контактне обличчя";</script>\n</body>\n</html>\n', encoding='utf-8')
    found = translate_falsefriend_scan(str(file), translate_falsefriend_rules(
        _rules_file(tmp_path, {'re': 'контактне обличчя', 'why': 'обличчя = лицо', 'to': 'контактна особа'})))
    assert len(found) == 3, [f['context'] for f in found]
    assert sorted(f['line'] for f in found) == [3, 5, 7]
    assert all(f['to'] == 'контактна особа' for f in found)


# ————— однозначные правки —————

def test_fixes_keeps_unambiguous_dedups_and_fixes_case():
    """Правки: только с `to`, дедуп по слову, заглавная в слове — заглавная и в замене."""
    found = [{'word': 'Пан Собака', 'to': 'пан собака', 'why': 'особа'},
             {'word': 'очки', 'to': 'окуляри', 'why': 'w'},
             {'word': 'очки', 'to': 'окуляри', 'why': 'w'},
             {'word': 'сварка', 'to': None, 'why': ' hinted'}]
    assert translate_falsefriend_fixes(found) == [
        {'from': 'Пан Собака', 'to': 'Пан собака', 'why': 'особа'},
        {'from': 'очки', 'to': 'окуляри', 'why': 'w'}]


@pytest.mark.xfail(strict=True, reason='BUG: translate_falsefriend_fixes приводит регистр только в одну сторону: '
                                       'для строчного слова с заглавной заменой (правило "[Пп]равило листа" → '
                                       '"Правило аркуша") правка получает заглавную и в середине предложения '
                                       'портит регистр; симметричного понижения нет')
def test_fixes_lowercase_word_gets_lowercase_replacement():
    """«…новое правило листа…» — замена обязана быть строчной: «правило аркуша»."""
    [fix] = translate_falsefriend_fixes([{'word': 'правило листа', 'to': 'Правило аркуша', 'why': 'w'}])
    assert fix['to'] == 'правило аркуша'


# ————— CLI —————

def test_main_scan_prints_and_writes_json_and_fixes(tmp_path, capsys):
    """CLI scan: --text по своему словарю, --json все находки, --fixes только однозначные."""
    rules, j, fx = _rules_file(tmp_path, {'re': '\\bсварка\\b', 'why': 'сора', 'to': None, 'hint': 'зварювання'},
                               {'re': '\\bочки\\b', 'why': 'окуляри', 'to': 'окуляри'}), tmp_path / 'f.json', \
                   tmp_path / 'fixes.json'
    rc = main(['scan', '--text', 'сварка була і очки блискітливі', '--rules', str(rules),
               '--json', str(j), '--fixes', str(fx)])
    out = capsys.readouterr().out
    assert rc == 0 and 'находок 2, из них однозначных правок 1' in out
    assert len(json.loads(j.read_text(encoding='utf-8'))) == 2
    assert json.loads(fx.read_text(encoding='utf-8')) == [{'from': 'очки', 'to': 'окуляри', 'why': 'окуляри'}]


# ————— подставные —————


def _rule_arkush():
    return {'re': 'правило листа', 'why': 'лист = письмо', 'to': 'Правило аркуша'}


def _rules_file(tmp_path, *rules):
    """Словарь правил во временном файле — свой, чтобы тесты не зависели от живого JSON."""
    path = tmp_path / 'rules.json'
    path.write_text(json.dumps(list(rules), ensure_ascii=False), encoding='utf-8')
    return path
