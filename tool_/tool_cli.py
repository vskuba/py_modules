"""
Подсказка «did you mean» для CLI: argparse-подкласс, где опечатка в имени подкоманды
или аргумента перестаёт быть тупиком.

Argparse на неверное имя отвечает сухо: `invalid choice: 'issue_text' (choose from issue,
issue-text, …)` или `unrecognized arguments: --slgu`. Из этого текста подсказка `issue-text`
не следует: список choices глазами не сканируют, и вызывающий перезапускает команду наугад.
Подкласс чинит это на месте:

* однозначный вариант имени, где `_` стоит вместо `-` (или наоборот), принимается сам:
  `issue_text` прогоняется как `issue-text`, без отказа;
* если это не однозначный вариант — к обычному сообщению дописывается
  `did you mean: <ближайшее>` по difflib, где `_` и `-` равны;
* подкоманды получают то же наследием: argparse подставляет `parser_class=type(self)`
  в `add_subparsers` сам.

    from tool_.tool_cli import ToolArgumentParser

    parser = ToolArgumentParser(description='Jira Cloud: задача, поиск, комментарий.')
    sub = parser.add_subparsers(dest='cmd', required=True)

⚠ Автопринятие варианта трогает только позицию, где ожидается подкоманда (или позиционный
`choices`), и только когда вариант один: пользовательские значения — JQL, текст комментария,
путь — не переписываются никогда. Значение опции (`--root dev_box`) при сканировании
пропускается как значение, а не как кандидат.
"""
import argparse
import difflib
import re
import sys

__all__ = ['ToolArgumentParser', 'tool_cli_closest']

_TOOL_CLI_CHOICE_RE = re.compile(r"invalid choice: (?P<value>'[^']*'|\"[^\"]*\"|\S+)")
_TOOL_CLI_UNRECOGNIZED_RE = re.compile(r"unrecognized arguments: (?P<rest>.+)")
_TOOL_CLI_CUTOFF = 0.6


def tool_cli_closest(name: str, candidates: list) -> list:
    """Ближайшие имена к опечатке; `_` и `-` равны, пустой список — если рядом ничего нет."""
    want = _flat(name)
    scored = []
    for cand in candidates:
        cand = str(cand)
        if cand == name:
            continue
        score = difflib.SequenceMatcher(None, want, _flat(cand)).ratio()
        if score >= _TOOL_CLI_CUTOFF:
            scored.append((score, cand))
    scored.sort(key=lambda p: (-p[0], p[1]))
    return [cand for _, cand in scored[:3]]


class ToolArgumentParser(argparse.ArgumentParser):
    """Argparse-парсер с подсказкой `did you mean` и автопринятием `_`/`-`-варианта имени."""

    def parse_known_args(self, args=None, namespace=None):
        argv = list(sys.argv[1:] if args is None else args)
        return super().parse_known_args(self._cli_accept_variants(argv), namespace)

    def error(self, message):
        hint = self._cli_hint(message)
        if hint:
            message = f'{message} — did you mean: {hint}?'
        super().error(message)

    # ── детали реализации ──

    def _cli_accept_variants(self, argv: list) -> list:
        """Первое имя в командной позиции, совпадающее с известным при `_`≡`-`, — исправлено."""
        names = self._cli_command_names()
        if not names:
            return argv
        flat = {}
        for name in names:
            flat.setdefault(_flat(name), set()).add(name)
        fixed, i = list(argv), 0
        while i < len(fixed):
            tok = fixed[i]
            if tok.startswith('-') and tok != '-':
                # значение известной опции, стоящее следующим токеном, — не кандидат
                opt, sep, _ = tok.partition('=')
                nxt = fixed[i + 1] if i + 1 < len(fixed) else None
                skip = (not sep and self._cli_option_takes_value(opt)
                        and nxt is not None and not nxt.startswith('-'))
                i += 2 if skip else 1
                continue
            if tok in names:
                break  # команда на месте: глубже в этом скане не переписываем
            hits = flat.get(_flat(tok))
            if hits and len(hits) == 1:
                repl = next(iter(hits))
                fixed[i] = repl
                self._print_message(f"{self.prog}: {tok} → {repl} ('_' и '-' равны)\n",
                                    sys.stderr)
                break
            i += 1
        return fixed

    def _cli_hint(self, message: str) -> str:
        """Приписка к тексту ошибки: ближайшие имена к опечатке, или '' если рядом ничего."""
        m = _TOOL_CLI_CHOICE_RE.search(message)
        if m:
            bad = m.group('value').strip('\'"')
            near = tool_cli_closest(bad, self._cli_command_names()) or \
                tool_cli_closest(bad, self._cli_value_names())
            return ' / '.join(near[:2])
        m = _TOOL_CLI_UNRECOGNIZED_RE.search(message)
        if m:
            options, commands = self._cli_option_names(), self._cli_command_names()
            near = []
            for tok in m.group('rest').split():
                pool = options if tok.startswith('-') else commands
                near += tool_cli_closest(tok, pool)[:1]
            return ' / '.join(dict.fromkeys(near[:4]))
        return ''

    def _cli_command_names(self) -> list:
        """Имена подкоманд и choices позиционных аргументов этого парсера."""
        names = []
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):
                names += list(action.choices)
            elif action.choices and not action.option_strings:
                names += [str(c) for c in action.choices]
        return names

    def _cli_value_names(self) -> list:
        """Значения choices вообще, включая choices опций — второй пул для подсказки."""
        names = []
        for action in self._actions:
            if action.choices:
                names += [str(c) for c in action.choices]
        return names

    def _cli_option_names(self) -> list:
        """Строки опций этого парсера и всех подпарсеров: unrecognized лечится и внутри подкоманды.
        `-h`/`--help` в подсказку не попадают: предлагать их — шум при любой опечатке."""
        opts = []
        for action in self._actions:
            opts += [s for s in action.option_strings if s not in ('-h', '--help')]
            if isinstance(action, argparse._SubParsersAction):
                for sub in action.choices.values():
                    if hasattr(sub, '_cli_option_names'):
                        opts += sub._cli_option_names()
        return opts

    def _cli_option_takes_value(self, option: str) -> bool:
        """Опция, за которой ровно одно значение (store/cint-type): его пропускать, не сканировать."""
        action = self._option_string_actions.get(option)
        return action is not None and action.nargs in (None, 1, argparse.PARSER)


def _flat(name) -> str:
    """Имя в форме сравнения: `_` и `-` равны."""
    return str(name).replace('_', '-')


if __name__ == '__main__':
    print(__doc__)
