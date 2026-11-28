import json

import pytest

from http_.http_graphql_drift import (http_graphql_drift_check, http_graphql_drift_check_js,
                                      http_graphql_drift_collect, http_graphql_drift_schema_load)
from http_.http_graphql_schema import http_graphql_schema_parse

SDL = '''schema { query: Query mutation: Mutation }
type Query {
  ping: String
}
type Mutation {
  createDepositAmountRule(input: PaymentProviderAmountRuleInput!): DepositAmountRule
  updateDepositAmountRule(input: PaymentProviderAmountRuleInput!, uuid: String!): DepositAmountRule
  drop(things: [String!]): String
}
type DepositAmountRule {
  uuid: String
  payment_providers: [PaymentProvider]
  country: [String]
  currency: String
  cid: String
  position: Int
  options: [PaymentProviderCurrency]
}
type PaymentProvider {
  uuid: String
  alias: String
  active: Boolean
  position: Int
  countryCodeBlacklist: CountryCodeBlacklist
}
type CountryCodeBlacklist {
  default: [String]
}
type PaymentProviderCurrency {
  currency: String
  amounts: [String]
  min: String
  max: String
}
input PaymentProviderAmountRuleInput {
  payment_providers: [String!]
  position: Int
  country: [String]
  currency: String
  cid: String
  options: [PaymentProviderCurrencyInput]
}
input PaymentProviderCurrencyInput {
  currency: String
  amounts: [String]
  min: String
  max: String
}
'''

# до CAS-1682: поле apm ещё живёт в запросе (git show 045853f^ в e2e-репозитории)
APM_QUERY = '''export const createDepositAmountRule = `
mutation createDepositAmountRule($input: PaymentProviderAmountRuleInput!) {
  createDepositAmountRule(input: $input) {
    uuid
    apm {
      uuid
      alias
      countryCodeBlacklist {
        default
      }
      position
      __typename
    }
    country
    cid
    options {
      currency
      amounts
      min
      max
      __typename
    }
    __typename
  }
}
`;
'''

# до CAS-1631: input-тип ещё зовётся DepositAmountRuleInput (git show 07896c8^)
OLD_INPUT_QUERY = '''export const updateDepositAmountRule = `
mutation updateDepositAmountRule(
  $input: DepositAmountRuleInput!
  $uuid: String!
) {
  updateDepositAmountRule(input: $input, uuid: $uuid) {
    uuid
    position
    apm {
      uuid
      alias
      active
      countryCodeBlacklist {
        default
      }
      __typename
    }
    country
    currency
    cid
    options {
      currency
      amounts
      min
      max
      __typename
    }
  }
}
`;
'''


@pytest.fixture(scope='module')
def types():
    return http_graphql_schema_parse(SDL)


def test_field_rename_apm_flagged_with_operation_path_and_line(types):
    problems = http_graphql_drift_check_js(APM_QUERY, types, file='graphqlQuery.js')
    assert [(p.kind, p.line, p.path) for p in problems] == \
        [('поле', 5, 'createDepositAmountRule.createDepositAmountRule.apm')]


def test_input_type_rename_flags_variable_decl_and_use(types):
    problems = http_graphql_drift_check_js(OLD_INPUT_QUERY, types, file='graphqlQuery.js')
    decl = [p for p in problems if p.kind == 'тип']
    assert len(decl) == 1 and decl[0].line == 3
    assert decl[0].suggestion == 'PaymentProviderAmountRuleInput'
    assert next(p for p in problems if 'переменной' in p.kind).line == 6
    assert next(p for p in problems if p.kind == 'поле').line == 9


def test_correct_query_produces_no_problems(types):
    fixed = APM_QUERY.replace('apm {', 'payment_providers {')
    assert http_graphql_drift_check_js(fixed, types, file='file.js') == []


def test_unknown_argument_suggests_close_name(types):
    problems = http_graphql_drift_check_js('mutation m { drop(thnks: []) }', types)
    assert problems[0].kind == 'аргумент'
    assert problems[0].suggestion == 'things'


def test_unknown_input_field_in_literal(types):
    problems = http_graphql_drift_check_js(
        'mutation m { createDepositAmountRule(input: {apm: [], postion: 1}) { uuid } }', types)
    assert sorted((p.kind, p.path.split('.')[-1]) for p in problems) == \
        [('поле input', 'apm'), ('поле input', 'postion')]


def test_variable_type_mismatch_and_nullability(types):
    problems = http_graphql_drift_check_js(
        'mutation m($u: Int!) { updateDepositAmountRule(uuid: $u) { uuid } }', types)
    assert problems[0].kind == 'тип переменной' and 'разные базовые типы' in problems[0].message
    problems = http_graphql_drift_check_js(
        'mutation m($u: String) { updateDepositAmountRule(uuid: $u) { uuid } }', types)
    assert 'допускает null' in problems[0].message
    assert http_graphql_drift_check_js(
        'mutation m($u: [String!]!) { drop(things: $u) }', types) == []


def test_undeclared_variable_and_unknown_fragment(types):
    problems = http_graphql_drift_check_js('query q { ...gone ping(v: $x) }', types)
    assert sorted(p.kind for p in problems) == ['аргумент', 'фрагмент']
    problems = http_graphql_drift_check_js('mutation q { drop(things: $y) }', types)
    assert problems[0].kind == 'переменная'


def test_fragment_definition_checked_once_by_name(types):
    js = 'const a = `query q { ...rule }`;\nconst b = `fragment rule on DepositAmountRule { apm }`;'
    problems = http_graphql_drift_check_js(js, types, file='f.js')
    assert [p.kind for p in problems] == ['поле'] and problems[0].line == 2


def test_inline_fragment_unknown_type_and_union():
    from http_.http_graphql_schema import http_graphql_schema_parse as parse
    problems = http_graphql_drift_check_js('query q { ping { ... on Ghost { id } } }',
                                          parse(SDL))
    assert problems[0].kind == 'тип'
    union = parse('type Query { thing: Thing }\nunion Thing = Bill | Coin\n'
                  'type Bill { amount: String }\ntype Coin { mint: String }')
    problems = http_graphql_drift_check_js('query q { thing { amount } }', union)
    assert problems and problems[0].kind == 'поле'
    assert http_graphql_drift_check_js('query q { thing { ... on Coin { mint } } }', union) == []


def test_interpolated_parts_are_never_reported(types):
    js = 'const q = `query q { ping ${field} ${alias}: ping(a: "${v}") }`;'
    problems = http_graphql_drift_check_js(js, types)
    assert all('_interp_' not in p.message for p in problems)
    assert [p.kind for p in problems] == ['аргумент']  # ругань только за реальный a:


def test_roots_from_schema_block_and_introspection_json(tmp_path):
    schema_file = tmp_path / 'schema.json'
    schema_file.write_text(json.dumps({'data': {'__schema': {
        'queryType': {'name': 'Root'}, 'mutationType': None,
        'types': [{'kind': 'OBJECT', 'name': 'Root', 'fields': [
            {'name': 'ping', 'args': [{'name': 'x', 'type': {'kind': 'SCALAR', 'name': 'Int'},
                                      'defaultValue': None}],
             'type': {'kind': 'SCALAR', 'name': 'String'}}]}]}}}), encoding='utf-8')
    types, roots = http_graphql_drift_schema_load(str(schema_file))
    assert roots == {'query': 'Root'}
    problems = http_graphql_drift_check([], [], types, roots)
    assert problems == []
    assert http_graphql_drift_check_js('query q { ping(x: 1) }', types, roots, 'f.js') == []
    assert http_graphql_drift_check_js('query q { ping(y: 1) }', types, roots)[0].kind \
        == 'аргумент'


def test_collect_walks_dirs_and_skips_noise(tmp_path):
    (tmp_path / 'node_modules').mkdir()
    (tmp_path / 'app.js').write_text('export const q = `query A { id }`;', encoding='utf-8')
    (tmp_path / 'node_modules' / 'x.js').write_text('export const q = `query Bad { id }`;',
                                                    encoding='utf-8')
    (tmp_path / 'schema.graphql').write_text(SDL, encoding='utf-8')
    operations, fragments = http_graphql_drift_collect([str(tmp_path)])
    assert [o.name for o in operations] == ['A'] and fragments == []


def test_parse_error_becomes_report_not_exception(types):
    problems = http_graphql_drift_check_js('const q = `query q { (;`;', types, file='broken.js')
    assert [p.kind for p in problems] == ['разбор'] and problems[0].file == 'broken.js'
