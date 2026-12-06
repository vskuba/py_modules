"""Тесты замазывания секретов — офлайн: ни браузера, ни базы, только строки и словари.

Проверяется не «функция вызвана», а результат в тексте: журнал прогона и тело
ошибки Playwright идут через этот модуль, и если в них останется хоть кусок
значения, в базу попадёт пароль. Отсюда и придирчивость к границам маски.
"""
import pytest

from browser_.scenario.browser_scenario_mask import (BROWSER_SCENARIO_MASK,
                                                    browser_scenario_mask,
                                                    browser_scenario_mask_data)

SECRETS = {'login': 'ivan@example.com', 'password': 'hunter2-pass'}


# ————— строка —————

def test_every_secret_value_is_hidden_in_text():
    """Playwright цитирует введённое в собственных сообщениях — `fill("hunter2-pass")`
    в тексте таймаута уехал бы в базу как есть."""
    line = browser_scenario_mask('timeout: fill("#pw") with "hunter2-pass" for ivan@example.com',
                                SECRETS)

    assert 'hunter2-pass' not in line and 'ivan@example.com' not in line
    assert BROWSER_SCENARIO_MASK in line


def test_text_without_secrets_comes_back_unchanged():
    """Маска не должна пережёвывать то, где прятать нечего: журнал читается по буквам."""
    line = browser_scenario_mask('selector .btn.buy не найден за 10000 мс', SECRETS)
    assert line == 'selector .btn.buy не найден за 10000 мс'


@pytest.mark.parametrize('text', ['', None])
def test_empty_text_returned_as_is(text):
    assert browser_scenario_mask(text, SECRETS) == text


def test_secret_shorter_than_limit_is_not_masked():
    """Затирать каждую «12» вреднее, чем оставить: от такой маски журнал перестаёт
    читаться. Порог — `BROWSER_SCENARIO_MASK_MIN_LEN`."""
    assert browser_scenario_mask('код 123 в поле otp', {'otp': '123'}) \
        == 'код 123 в поле otp'
    # Ровно порог — уже секрет, граница включительно.
    assert '4321' not in browser_scenario_mask('код 4321', {'otp': '4321'})


def test_non_string_secret_value_is_still_masked():
    """Значение из `.env` приходит и числом — приведение к строке здесь не украшение."""
    assert '90817263' not in browser_scenario_mask('pin=90817263', {'pin': 90817263})


def test_each_occurrence_is_masked():
    """Значение встречается в тексте не один раз (поле, эхо в ошибке, повтор формы)."""
    line = browser_scenario_mask('hunter2-pass hunter2-pass', {'password': 'hunter2-pass'})
    assert line == f'{BROWSER_SCENARIO_MASK} {BROWSER_SCENARIO_MASK}'


def test_no_secrets_leaves_text_alone():
    assert browser_scenario_mask('что-то случилось', {}) == 'что-то случилось'


@pytest.mark.xfail(strict=True, reason='BUG: значения секрета затираются в порядке словаря, '
                                       'и если короткое значение стоит внутри длинного, от '
                                       'длинного остаётся хвост — кусок пароля уезжает в журнал')
def test_secret_containing_another_is_fully_hidden():
    """Логин «ivan» и пароль «ivan2024» — обычный набор; хвост пароля в журнале —
    не замазанный секрет. Лечится затиранием по убыванию длины."""
    line = browser_scenario_mask('fill("ivan2024")', {'login': 'ivan', 'password': 'ivan2024'})

    assert '2024' not in line, line


# ————— дерево собранных записей —————

def test_mask_data_walks_lists_and_dicts_to_the_leaves():
    """Данные приезжают не строкой: в теле запроса входа лежит пароль, в записи
    консоли — то, что страница о нём напечатала. Плоское замазывание это бы пропустило."""
    data = [{'user': 'ivan@example.com',
             'form': {'login': 'ivan@example.com', 'note': ['пусто', 'пароль hunter2-pass']}}]

    masked = browser_scenario_mask_data(data, SECRETS)

    assert 'hunter2-pass' not in str(masked) and 'ivan@example.com' not in str(masked)
    assert masked[0]['form']['note'][0] == 'пусто', 'структура дерева не поехала'
    assert masked[0]['user'].startswith(BROWSER_SCENARIO_MASK)


def test_mask_data_on_plain_string_is_the_same_mask():
    assert browser_scenario_mask_data('пароль hunter2-pass', SECRETS) \
        == browser_scenario_mask('пароль hunter2-pass', SECRETS)


def test_mask_data_keeps_non_text_values_and_empty_tree():
    """Числа, `None` и пустоту маска не превращает в строки: `extract` кладёт и не-текст."""
    assert browser_scenario_mask_data([None, 7, True, {'a': []}], SECRETS) \
        == [None, 7, True, {'a': []}]
    assert browser_scenario_mask_data([], SECRETS) == []
    assert browser_scenario_mask_data(None, SECRETS) is None


def test_mask_data_of_net_rows_hides_body_but_keeps_the_row_shape():
    """Запись перехвата (`net_dump`) — рядок со `body`: форма ряда обязана пережить
    маску, иначе разбор «чем страница постит» перестанет разбираться."""
    rows = [{'method': 'POST', 'url': 'https://site/login', 'status': 200,
             'body': 'user=ivan@example.com&password=hunter2-pass'}]

    [row] = browser_scenario_mask_data(rows, SECRETS)

    assert row['method'] == 'POST' and row['url'] == 'https://site/login' and row['status'] == 200
    assert row['body'] == f'user={BROWSER_SCENARIO_MASK}&password={BROWSER_SCENARIO_MASK}'
