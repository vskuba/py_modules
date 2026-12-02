"""Код → схема: разбор на трёх языках, сценарии, передача данных, находки, отрисовка.

Код примеров — маленькая «интеграция» с тем же устройством, что у Nuvei: депозит пишет токен
в `extra`, опрос статуса его читает, уведомление выбрасывает результат проверки подписи.
"""
import pytest

pytest.importorskip('tree_sitter_language_pack')

from code_.map.code_map import code_map  # noqa: E402
from code_.map.code_map_check import code_map_check  # noqa: E402
from code_.map.code_map_model import code_map_model  # noqa: E402
from code_.map.code_map_parse import code_map_parse  # noqa: E402
from code_.map.code_map_render import code_map_render_data, code_map_render_flow  # noqa: E402

PHP = '''<?php
class ApiManager {
    private const PAY_URL = '/api/v1/pay.do';
    private const STATUS_URL = '/api/v1/status.do';
    public function sendDeposit($payment) {
        $extra = $payment->getExtra();
        $extra['session_token'] = $this->token();
        $this->em->flush();
        return $this->client->sendRequest('pay', self::PAY_URL, []);
    }
    public function sendStatus($payment) {
        $token = $payment->getExtra()['session_token'] ?? null;
        return $this->client->sendRequest('status', self::STATUS_URL, [$token]);
    }
    private function token() {
        throw new InvalidArgumentException('no token');
    }
}
class DepositProcessor {
    public function process($data) { return $this->apiManager->sendDeposit($data); }
}
class StatusProvider {
    public function status($payment) { return $this->apiManager->sendStatus($payment); }
}
class Signature {
    public function validateNotification(array $n): bool { return $n['sum'] === 'x'; }
}
class NotificationProcessor {
    public function handle($notification) {
        $this->signature->validateNotification($notification);
        if (!empty($notification['cres'])) { return $notification['cres']; }
        return $this->find($notification['PPP_ID']);
    }
}
'''

PY = '''
import requests

def deposit_send(payment):
    payment.extra['session_token'] = 't'
    return requests.post('https://psp.example/pay', json={})

def status_check(payment):
    return requests.get('https://psp.example/status', params={'t': payment.extra.get('session_token')})
'''

JS = '''
async function pay(body) {
  const res = await fetch('/api/pay', {method: 'POST'});
  if (!body.ok) { throw new Error('bad'); }
  return res;
}
'''


@pytest.fixture
def php(tmp_path):
    (tmp_path / 'Api.php').write_text(PHP)
    return tmp_path


def _model(path):
    return code_map_model(code_map_parse([str(path)]))


def test_parse_php_resolves_class_constants_and_marks_dropped_call(php):
    facts = code_map_parse([str(php)])
    assert facts['consts']['ApiManager::PAY_URL'] == '/api/v1/pay.do'
    handle = next(func for func in facts['funcs'] if func['name'] == 'handle')
    call = next(event for event in handle['events'] if event.get('name') == 'validateNotification')
    assert call['used'] is False


def test_entries_are_public_functions_nobody_calls(php):
    labels = {scenario['label'] for scenario in _model(php)['scenarios']}
    assert {'DepositProcessor.process', 'StatusProvider.status', 'NotificationProcessor.handle'} <= labels
    assert 'ApiManager.sendDeposit' not in labels           # его зовёт процессор — он не вход


def test_calls_unfold_into_actions_with_endpoints(php):
    deposit = next(s for s in _model(php)['scenarios'] if s['label'] == 'DepositProcessor.process')
    kinds = [(step['kind'], step['label']) for step in deposit['steps'] if step['kind'] != 'key']
    assert ('throw', 'InvalidArgumentException') in kinds and ('db', 'flush') in kinds
    assert ('external', 'pay.do') in kinds


def test_key_written_by_one_scenario_and_read_by_another_is_shared(php):
    keys = _model(php)['keys']
    assert set(keys) == {'session_token'}
    assert {ref['scenario'] for ref in keys['session_token']['read']} == {'StatusProvider::status'}


def test_findings_drop_is_crit_and_input_read_without_check_is_minor(php):
    findings = code_map_check(_model(php))
    kinds = [(item['kind'], item['level']) for item in findings]
    assert kinds[0] == ('drop', 'crit')
    unsafe = [item['text'] for item in findings if item['kind'] == 'unsafe']
    assert any('PPP_ID' in text for text in unsafe)
    assert not any('cres' in text for text in unsafe)         # проверен `!empty` — дальше спокойно


def test_python_and_javascript_parse_into_same_model(tmp_path):
    (tmp_path / 'pay.py').write_text(PY)
    (tmp_path / 'pay.js').write_text(JS)
    model = _model(tmp_path)
    steps = {(step['kind'], step['label']) for scenario in model['scenarios'] for step in scenario['steps']}
    assert ('external', 'pay') in steps and ('external', 'requests.post') not in steps
    assert ('throw', 'Error') in steps
    assert 'session_token' in model['keys']


def test_render_data_and_flow_are_mermaid(php):
    model = _model(php)
    assert code_map_render_data(model).startswith('flowchart LR') and 'session_token' in code_map_render_data(model)
    handle = next(s for s in model['scenarios'] if s['label'] == 'NotificationProcessor.handle')
    flow = code_map_render_flow(handle, code_map_check(model), model['keys'])
    assert flow.startswith('sequenceDiagram') and 'rect rgba(198,40,40' in flow


def test_code_map_writes_page_and_model(php, tmp_path):
    import json
    import re
    result = code_map([str(php)], str(tmp_path / 'out'))
    page = (tmp_path / 'out' / 'index.html').read_text()
    assert page.count('class="mermaid"') == 0 and 'data-tab="flow"' in page and 'data-tab="classes"' in page
    data = json.loads(re.search(r'id="code-map-data">(.*?)</script>', page, re.S).group(1).replace('<\\/', '</'))
    root = data['dirs']['']
    assert {'content', 'classes', 'calls'} <= set(root['views']) and root['views']['classes']['text'].startswith('classDiagram')
    assert data['flows'] and all(flow['text'].count('flowchart TB') == 1 for flow in data['flows'].values())
    assert len(data['seqs']) == result['scenarios'] and all(isinstance(seq['meta'], list) for seq in data['seqs'])
    assert result['scenarios'] >= 3 and result['langs'] == ['php']


def test_flowchart_has_decisions_with_yes_no_branches(php):
    from code_.map.code_map_render import code_map_render_flowchart
    model = _model(php)
    by_id = {func['id']: func for func in model['funcs']}
    handle = next(func for func in model['funcs'] if func['name'] == 'handle')
    meta = {}
    text = code_map_render_flowchart(handle, by_id, str(php), meta)
    assert '-->|да|' in text and '-->|нет|' in text and 'en(["конец"])' in text
    assert any(item['k'] == 'cond' for item in meta.values()) and meta['st']['fn'] == handle['id']


def test_tree_lists_all_files_and_cards_know_actions_and_scenarios(php, tmp_path):
    from code_.map.code_map_render_tree import code_map_render_tree_html, code_map_render_tree_index
    (php / 'lib').mkdir()
    (php / 'lib' / 'Quiet.php').write_text('<?php class Quiet { public function f() { return 1; } }')
    facts = code_map_parse([str(php)])
    model = code_map_model(facts)
    index = code_map_render_tree_index(model, code_map_check(model), facts['funcs'], facts['paths'], str(php))
    assert set(index['files']) == {'Api.php', 'lib/Quiet.php'}
    card = index['files']['Api.php']
    assert {'external', 'db', 'throw', 'drop'} <= {step['kind'] for step in card['steps']}
    assert card['worst'] == 'crit' and len(card['scenarios']) >= 3
    tree = code_map_render_tree_html(index, 'proj')
    assert 'data-file="lib/Quiet.php"' in tree and 'quiet' in tree and 'data-dir' in tree


def test_describe_keeps_only_steps_grounded_in_function_lines():
    from code_.map.code_map_describe import code_map_describe_check
    answer = '''Вот: {"summary": "Собирает данные для запроса", "input": "", "output": "данные запроса",
      "steps": [{"do": "берёт сумму платежа", "kind": "read", "if": "", "lines": [11, 12]},
                {"do": "выдуманный шаг", "kind": "send", "if": "", "lines": [99]},
                {"do": "странный вид", "kind": "dance", "if": "", "lines": [11]},
                {"do": "сообщает об ошибке", "kind": "error", "if": "суммы нет", "lines": [13]}]}'''
    plain = code_map_describe_check(answer, 10, 14)
    assert [step['do'] for step in plain['steps']] == ['берёт сумму платежа', 'сообщает об ошибке']
    assert plain['input'] == 'ничего' and plain['steps'][1]['if'] == 'суммы нет'
    assert code_map_describe_check('не json', 1, 5) == {}


def test_describe_uses_cache_and_plain_steps_drive_the_flowchart(php, tmp_path):
    from code_.map.code_map_describe import code_map_describe
    from code_.map.code_map_render import code_map_render_flowchart
    facts = code_map_parse([str(php)])
    handle = next(func for func in facts['funcs'] if func['name'] == 'handle')
    calls = []

    def fake(source, system):
        calls.append(source)
        first = handle['line'] + 1
        return ('{"summary": "Принимает уведомление провайдера", "input": "уведомление", "output": "ответ",'
                f' "steps": [{{"do": "проверяет подпись", "kind": "check", "if": "", "lines": [{first}]}},'
                f' {{"do": "ищет платёж", "kind": "read", "if": "есть подтверждение", "lines": [{first + 1}]}}]}}')

    cache = tmp_path / 'describe.json'
    first = code_map_describe([handle], call=fake, cache_path=cache, contexts={handle['id']: 'вход каркаса'})
    again = code_map_describe([handle], call=fake, cache_path=cache, contexts={handle['id']: 'вход каркаса'})
    assert len(calls) == 1 and first == again and 'вход каркаса' in calls[0]
    model = _model(php)
    by_id = {func['id']: func for func in model['funcs']}
    meta = {}
    text = code_map_render_flowchart(by_id[handle['id']], by_id, str(php), meta, first[handle['id']])
    assert 'проверяет подпись' in text and 'есть подтверждение?' in text and 'validateNotification' not in text
    assert meta['st']['t'] == 'Принимает уведомление провайдера' and meta['st']['in'] == 'уведомление'
