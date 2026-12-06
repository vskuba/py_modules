"""Тесты маски `http_shot` — офлайн: только `http_shot_mask` / `http_shot_leaks`, playwright не нужен."""
from http_.http_shot import (HTTP_SHOT_MASK, HTTP_SHOT_PII, http_shot_leaks,
                             http_shot_mask)


def test_camel_case_key_from_caller_masks_camel_case_data():
    """`keys={'merchantId'}` маскирует и `merchantId`, и `MerchantID`: регистр не важен ни в наборе, ни в данных.

    Раньше сравнение резало в нижний регистр только ключ данных — camelCase из
    вызывающего не совпадал ни с чем и молча не мазал ничего.
    """
    masked = http_shot_mask({'merchantId': 'M-777', 'MerchantID': 'M-778',
                             'amount': 500}, {'merchantId'})
    assert masked['merchantId'] == '••••••'
    assert masked['MerchantID'] == '••••••'
    assert masked['amount'] == 500


def test_camel_case_key_collapses_case_insensitively():
    """`collapse={'merchantDetails'}` сворачивает и `merchantDetails`, и `MerchantDetails`."""
    masked = http_shot_mask({'merchantDetails': {'a': 1}, 'MerchantDetails': [1, 2],
                             'other': {'b': 2}}, collapse={'merchantDetails'})
    assert masked['merchantDetails'] == '{…}'
    assert masked['MerchantDetails'] == '[…]'
    assert masked['other'] == {'b': 2}


def test_pii_preset_masks_nested_recipient_phone():
    """`keys=HTTP_SHOT_MASK | HTTP_SHOT_PII` закрывает телефон клиента в глубине ответа."""
    response = {'id': 'pay_1',
                'recipientDetails': {'firstName': 'Ada', 'phoneNumber': '+380670001122',
                                     'bankAccount': 'UA12345'}}
    masked = http_shot_mask(response, HTTP_SHOT_MASK | HTTP_SHOT_PII)
    assert masked['recipientDetails']['phoneNumber'] == '••••••'
    assert masked['recipientDetails']['firstName'] == '••••••'
    assert masked['recipientDetails']['bankAccount'] == 'UA12345'
    assert masked['id'] == 'pay_1'


def test_pii_preset_keys_are_case_insensitive_too():
    """Пресет по ключу бэкенда в другом регистре (`Phone_Number` нет, а `PHONENUMBER` — есть)."""
    masked = http_shot_mask({'PHONENUMBER': '+380670001122'}, HTTP_SHOT_PII)
    assert masked['PHONENUMBER'] == '••••••'


def test_leaks_guard_reports_surviving_values():
    """Страховка после маски: замазанное — пусто, секрет под чужим именем — в списке."""
    ok = http_shot_mask({'password': 'hunter22', 'amount': 1}, HTTP_SHOT_MASK)
    assert http_shot_leaks(ok, ['hunter22']) == []

    bad = {'user': {'login': 'hunter22', 'amount': 1}}  # секрет ушёл под именем вне списка
    assert http_shot_leaks(http_shot_mask(bad, HTTP_SHOT_MASK), ['hunter22']) == ['hunter22']


def test_leaks_guard_ignores_empty_needles():
    assert http_shot_leaks({'a': 1}, ['', None]) == []


def test_redirect_card_highlights_params_and_masks_signature():
    """Редирект: параметры итоговой ссылки таблицей, нужные подсвечены, подпись замазана и в прежних шагах."""
    from http_.http_shot import http_shot_redirect_html
    page = http_shot_redirect_html(
        'Back to the brand', 'https://brand.test/result?status=FAILED&repeatable=true&signature=abc123sig',
        highlight=['repeatable'],
        hops=[{'url': 'https://psp.test/payment-result/x?signature=hopsecret9&status=FAILED',
               'label': 'Provider → Cashier', 'status': 302}])
    assert 'abc123sig' not in page and 'hopsecret9' not in page
    assert 'signature=••••••&amp;status=FAILED' in page          # маска в адресе шага — не %E2%80%A2
    assert '<tr class="hit"><td>repeatable</td><td>true</td></tr>' in page
    assert '<tr class=""><td>status</td><td>FAILED</td></tr>' in page
    assert 'https://brand.test/result<' in page and 'Provider → Cashier' in page and '▼ 302' in page
    assert 'Authorization' not in page
