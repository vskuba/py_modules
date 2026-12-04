"""Тесты `ToolArgumentParser`: автопринятие `_`/`-`-варианта имени, подсказка
`did you mean` при опечатке, и что пользовательские значения не переписываются."""
import pytest

from tool_.tool_cli import ToolArgumentParser, tool_cli_closest


def _jira_like() -> ToolArgumentParser:
    """Копия CLI jira_api: опция до подкоманды, подкоманды с дефисом."""
    p = ToolArgumentParser(prog='jira_api.py')
    p.add_argument('--root', default='.')
    sub = p.add_subparsers(dest='cmd', required=True)
    pi = sub.add_parser('issue')
    pi.add_argument('key')
    pi.add_argument('--json', action='store_true')
    pt = sub.add_parser('issue-text')
    pt.add_argument('key')
    return p


def test_closest_treats_underscore_and_dash_as_equal():
    assert tool_cli_closest('payment_gateway', ['payment-gateway', 'x402']) == ['payment-gateway']


def test_closest_empty_for_garbage_and_skips_exact():
    assert tool_cli_closest('x', ['issue-text', 'search']) == []
    assert tool_cli_closest('search', ['search', 'searxh']) == ['searxh']


def test_underscore_variant_of_subcommand_is_accepted(capsys):
    """`issue_text` прогоняется как `issue-text` — без отказа, с пометкой в stderr."""
    ns = _jira_like().parse_args(['issue_text', 'ABC-1'])

    assert ns.cmd == 'issue-text'
    assert ns.key == 'ABC-1'
    assert 'issue_text → issue-text' in capsys.readouterr().err


def test_variant_after_option_before_command_is_accepted():
    ns = _jira_like().parse_args(['--root', '.', 'issue_text', 'ABC-1'])

    assert ns.cmd == 'issue-text'


def test_option_value_is_never_rewritten():
    """Значение опции, совпадающее с вариантом команды после `_`≡`-`, остаётся значением."""
    p = ToolArgumentParser(prog='x')
    p.add_argument('--dir', default='')
    sub = p.add_subparsers(dest='cmd')
    sub.add_parser('dev-box').add_argument('key')

    ns = p.parse_args(['--dir', 'dev_box', 'dev-box', 'K-1'])

    assert ns.dir == 'dev_box'
    assert ns.cmd == 'dev-box'


def test_positional_choices_variant_is_accepted(capsys):
    """Так же чинится позиционный `choices` (стиль circleci_api: `job_log` → `job-log`)."""
    p = ToolArgumentParser(prog='circleci_api.py')
    p.add_argument('cmd', choices=['pipelines', 'job-log'])

    ns = p.parse_args(['job_log'])

    assert ns.cmd == 'job-log'
    assert 'job_log → job-log' in capsys.readouterr().err


def test_invalid_choice_gets_did_you_mean(capsys):
    """Опечатка в подкоманде — обычный отказ (код 2) плюс `did you mean: <ближайшее>`."""
    with pytest.raises(SystemExit) as gone:
        _jira_like().parse_args(['issue_textx', 'ABC'])

    assert gone.value.code == 2
    err = capsys.readouterr().err
    assert 'invalid choice' in err
    assert 'did you mean: issue-text' in err


def test_garbage_without_close_match_gets_no_hint(capsys):
    """`x` ни на что не похож — выдумывать подсказку неверно, только обычный отказ."""
    with pytest.raises(SystemExit):
        _jira_like().parse_args(['x'])

    assert 'did you mean' not in capsys.readouterr().err


def test_ambiguous_variant_not_accepted_but_offered(capsys):
    """Два кандидата после `_`≡`-` — не автопринятие, а подсказка со обоими."""
    p = ToolArgumentParser(prog='x')
    p.add_argument('cmd', choices=['a-b_c', 'a_b-c'])

    with pytest.raises(SystemExit):
        p.parse_args(['a_b_c'])  # != ни одному буквально, после нормализации — обоим

    err = capsys.readouterr().err
    assert 'a-b_c' in err and 'a_b-c' in err


def test_unrecognized_flag_of_subparser_gets_hint(capsys):
    """Лишний флаг внутри подкоманды виден сверху — подсказка идёт по всем опциям."""
    with pytest.raises(SystemExit):
        _jira_like().parse_args(['issue', 'ABC', '--jsonn'])

    assert 'did you mean: --json?' in capsys.readouterr().err


def test_plain_parser_behaviour_unchanged():
    """Успешный разбор точных имён — без правок argv и постороннего вывода."""
    ns = _jira_like().parse_args(['issue', 'ABC-1', '--json'])

    assert (ns.cmd, ns.key, ns.json) == ('issue', 'ABC-1', True)
