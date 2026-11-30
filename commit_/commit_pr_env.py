"""
Фича в среды до master — одна команда: PR ветки в `dev` и `staging`, merge, а при
конфликте — синк базы в среду с разбором lock-файлов.

Порядок проверки правки на сервисах Cashier: фича сначала уходит в `dev` и
`staging` (там её проверяют), и только потом — в `master` (`commit_pr_ship`).
Вручную это два PR на репозиторий, повторы `gh` на сетевых промахах и — когда
среда разошлась с базой — синк `merge/<base>-into-<среда>`. На синке рядовой
конфликт — `composer.lock`: у среды и базы разный `content-hash` и блоки пакетов.
Разбирать его руками опасно: на TIER3-1647 (2026-11-30) один из двух конфликтов
файла остался с маркерами `<<<<<<<` и уехал в `staging`, сборка среды упала бы.

## Что здесь

* `commit_pr_env(root, envs=('dev','staging'), base='master', title, body, sync_base=True, dry=False)`
  — пуш ветки, PR в каждую среду, merge; PR в конфликте и `sync_base` — сначала
  синк базы в среду (`commit_pr_env_sync`), потом снова PR фичи. Вернуть
  `{среда: {'pr', 'state', 'sync'}}`.
* `commit_pr_env_sync(root, base, env, dry=False)` — синк базы в среду: временная
  ветка от среды, merge базы; конфликты **только** в lock-файлах, чей манифест
  после слияния совпал с базовым, решаются версией базы; любой другой конфликт —
  отказ с перечнем файлов, слияние отменяется. Перед коммитом — проверка маркеров
  и JSON lock-файлов.
* `commit_pr_env_markers(root, paths)` — строки с маркерами конфликта в файлах:
  `[(путь, номер строки, текст)]`; пусто — чисто.

⚠ Lock-файл берётся у базы целиком, только если манифест (`composer.json`,
`package.json`) после слияния равен базовому байт в байт: тогда lock базы ему
соответствует. Иначе lock надо пересобирать менеджером пакетов — это решение
человека, модуль отказывается.
⚠ Мерж — только merge-commit (`--merge --admin`), как в `commit_pr_ship`.
⚠ После работы модуль возвращает репозиторий на исходную ветку.

CLI (из каталога репозитория, на фичевой ветке):

    python3 -m commit_.commit_pr_env --title "TIER-1647 Papaya Pay" --body "…"
    python3 -m commit_.commit_pr_env --envs dev            # только dev
    python3 -m commit_.commit_pr_env --no-sync             # конфликт — отказ, без синка
    python3 -m commit_.commit_pr_env --dry                 # план без действий
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from commit_.commit_pr_ship import commit_pr_ship_pr_ensure, commit_pr_ship_retry

# Lock-файл → манифест, которому он соответствует.
COMMIT_PR_ENV_LOCKS = {
    'composer.lock': 'composer.json',
    'package-lock.json': 'package.json',
    'yarn.lock': 'package.json',
    'pnpm-lock.yaml': 'package.json',
}

_PROTECTED = ('master', 'main', 'dev', 'staging')
_MARKER = re.compile(r'^(<{7}|>{7})( |$)|^={7}$')
_MERGEABLE_WAIT = 60


def commit_pr_env(root: str = '.', envs=('dev', 'staging'), base: str = 'master',
                  title: str = '', body: str = '', sync_base: bool = True,
                  dry: bool = False) -> dict:
    """Фичевую ветку — PR'ами в каждую среду.

    Args:
        root: каталог репозитория, текущая ветка — фичевая.
        envs: среды по порядку.
        base: база синка, когда среда разошлась с ней (`master`).
        title: заголовок PR; пусто — «<последний коммит> into <среда>».
        body: тело PR.
        sync_base: PR в конфликте → синк базы в среду и повтор; False — отказ.
        dry: только план.

    Returns:
        `{среда: {'pr': номер, 'state': 'merged'|'dry', 'sync': итог синка или None}}`.

    Raises:
        RuntimeError: ветка защищённая, дерево грязное, конфликт не решился синком.
    """
    branch = _git(root, 'rev-parse', '--abbrev-ref', 'HEAD')
    if branch in _PROTECTED:
        raise RuntimeError(f'текущая ветка {branch} защищённая — нужна фичевая')
    if _git(root, 'status', '--porcelain', '--untracked-files=no'):
        raise RuntimeError('в дереве незакоммиченные изменения отслеживаемых файлов')
    subject = title or _git(root, 'log', '-1', '--format=%s')
    if dry:
        for env in envs:
            print(f'· {branch} → {env}: PR + merge; конфликт → синк {base}→{env}, повтор')
        return {env: {'pr': None, 'state': 'dry', 'sync': None} for env in envs}
    commit_pr_ship_retry(['git', 'push', '-u', 'origin', branch], cwd=root)
    out = {}
    try:
        for env in envs:
            out[env] = _env_one(root, branch, env, base, f'{subject} into {env}', body, sync_base)
    finally:
        _git(root, 'checkout', branch)
    return out


def commit_pr_env_sync(root: str, base: str, env: str, dry: bool = False) -> dict:
    """Синк базы в среду с разбором lock-файлов.

    Returns:
        `{'pr', 'state': 'merged'|'already'|'dry', 'resolved': [lock-файлы, взятые у базы]}`.

    Raises:
        RuntimeError: конфликт вне lock-файлов, манифест разошёлся с базой,
                      остались маркеры или lock не JSON — слияние отменено.
    """
    tmp = f'merge/{base}-into-{env}'
    commit_pr_ship_retry(['git', 'fetch', 'origin', env, base], cwd=root)
    _git(root, 'checkout', '-B', tmp, f'origin/{env}')
    got = subprocess.run(['git', 'merge', '--no-ff', '--no-commit', f'origin/{base}'],
                         cwd=root, capture_output=True, text=True)
    if 'Already up to date' in got.stdout + got.stderr:
        return {'pr': None, 'state': 'already', 'resolved': []}
    try:
        resolved = _resolve_locks(root, base)
        staged = _git(root, 'diff', '--cached', '--name-only').splitlines()
        _check_clean(root, staged)
    except RuntimeError:
        subprocess.run(['git', 'merge', '--abort'], cwd=root, capture_output=True)
        raise
    if dry:
        subprocess.run(['git', 'merge', '--abort'], cwd=root, capture_output=True)
        return {'pr': None, 'state': 'dry', 'resolved': resolved}
    note = f'; lock-файлы взяты у {base}: {", ".join(resolved)}' if resolved else ''
    _git(root, 'commit', '--no-edit', '-m', f'Merge {base} into {env}{note}')
    commit_pr_ship_retry(['git', 'push', '-f', 'origin', tmp], cwd=root)
    pr = commit_pr_ship_pr_ensure(root, tmp, env, f'Merge {base} into {env}',
                                  f'Sync {base} into {env}.' + (
                                      f' Conflicts only in {", ".join(resolved)}: taken from '
                                      f'{base}, the manifest equals {base}.' if resolved else ''))
    _merge(root, pr)
    return {'pr': pr, 'state': 'merged', 'resolved': resolved}


def commit_pr_env_markers(root: str, paths) -> list:
    """Маркеры конфликта: `[(путь, номер строки, строка)]` по существующим файлам."""
    found = []
    for rel in paths:
        path = Path(root) / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        hits = [(rel, n, line[:40]) for n, line in enumerate(text.splitlines(), 1) if _MARKER.match(line)]
        # Одиночный `=======` — заголовок Markdown, маркер он только рядом с `<<<<<<<`/`>>>>>>>`.
        if any(not line.startswith('=') for _, _, line in hits):
            found.extend(hits)
    return found


def _env_one(root: str, branch: str, env: str, base: str, title: str, body: str,
             sync_base: bool) -> dict:
    """Одна среда: PR, при конфликте — синк и повторная проверка, merge."""
    pr = commit_pr_ship_pr_ensure(root, branch, env, title, body)
    sync = None
    if _mergeable(root, pr) == 'CONFLICTING':
        if not sync_base:
            raise RuntimeError(f'PR #{pr} {branch}→{env} в конфликте; синк выключен')
        sync = commit_pr_env_sync(root, base, env)
        if _mergeable(root, pr) == 'CONFLICTING':
            files = _conflict_files(root, env, branch)
            raise RuntimeError(f'PR #{pr} {branch}→{env} в конфликте и после синка: '
                               f'{", ".join(files) or "?"}')
    _merge(root, pr)
    return {'pr': pr, 'state': 'merged', 'sync': sync}


def _resolve_locks(root: str, base: str) -> list:
    """Конфликтные lock-файлы — версией базы, если манифест равен базовому."""
    conflicted = _git(root, 'diff', '--name-only', '--diff-filter=U').splitlines()
    alien = [f for f in conflicted if Path(f).name not in COMMIT_PR_ENV_LOCKS]
    if alien:
        raise RuntimeError(f'конфликт вне lock-файлов: {", ".join(alien)} — решать руками')
    resolved = []
    for lock in conflicted:
        manifest = str(Path(lock).with_name(COMMIT_PR_ENV_LOCKS[Path(lock).name]))
        if _git(root, 'diff', f'origin/{base}', '--', manifest):
            raise RuntimeError(f'{lock}: {manifest} после слияния отличается от {base} — '
                               'lock надо пересобрать менеджером пакетов')
        _git(root, 'checkout', f'origin/{base}', '--', lock)
        _git(root, 'add', lock)
        resolved.append(lock)
    return resolved


def _check_clean(root: str, paths: list) -> None:
    """Ни маркеров, ни битого JSON в lock-файлах слияния."""
    markers = commit_pr_env_markers(root, paths)
    if markers:
        raise RuntimeError('маркеры конфликта: ' + '; '.join(f'{p}:{n}' for p, n, _ in markers[:10]))
    for rel in paths:
        if rel.endswith(('.lock', '.json')) and Path(rel).name in COMMIT_PR_ENV_LOCKS \
                and (Path(root) / rel).is_file():
            try:
                json.loads((Path(root) / rel).read_text(encoding='utf-8'))
            except ValueError as exc:
                raise RuntimeError(f'{rel} не JSON после слияния: {exc}') from exc


def _conflict_files(root: str, env: str, branch: str) -> list:
    """Файлы, которые не сольются: `git merge-tree` без касания дерева."""
    commit_pr_ship_retry(['git', 'fetch', 'origin', env], cwd=root)
    got = subprocess.run(['git', 'merge-tree', '--write-tree', '--name-only',
                          f'origin/{env}', branch], cwd=root, capture_output=True, text=True)
    files = []
    for line in got.stdout.splitlines()[1:]:
        if not line:
            break
        files.append(line)
    return files


def _mergeable(root: str, pr: int) -> str:
    """MERGEABLE / CONFLICTING; GitHub считает это не сразу — ждём выхода из UNKNOWN."""
    deadline = time.monotonic() + _MERGEABLE_WAIT
    state = 'UNKNOWN'
    while time.monotonic() < deadline:
        state = json.loads(_gh(root, 'pr', 'view', str(pr), '--json', 'mergeable'))['mergeable']
        if state != 'UNKNOWN':
            return state
        time.sleep(3)
    return state


def _merge(root: str, pr: int) -> None:
    """Merge-commit с правами админа и ожидание MERGED."""
    _gh(root, 'pr', 'merge', str(pr), '--merge', '--admin')
    deadline = time.monotonic() + _MERGEABLE_WAIT
    while time.monotonic() < deadline:
        if json.loads(_gh(root, 'pr', 'view', str(pr), '--json', 'state'))['state'] == 'MERGED':
            return
        time.sleep(2)
    raise RuntimeError(f'PR #{pr} не слился за {_MERGEABLE_WAIT}с')


def _gh(root: str, *argv: str) -> str:
    return commit_pr_ship_retry(['gh', *argv], cwd=root)


def _git(root: str, *argv: str) -> str:
    got = subprocess.run(['git', *argv], cwd=root, capture_output=True, text=True)
    if got.returncode != 0:
        raise RuntimeError(f"git {' '.join(argv)} -> {(got.stderr or got.stdout).strip()[-300:]}")
    return got.stdout.rstrip('\n')


def _cli() -> None:
    ap = argparse.ArgumentParser(description='фичевая ветка PR-ами в dev/staging, синк базы при конфликте')
    ap.add_argument('--root', default='.')
    ap.add_argument('--envs', default='dev,staging', help='среды через запятую')
    ap.add_argument('--base', default='master')
    ap.add_argument('--title', default='')
    ap.add_argument('--body', default='')
    ap.add_argument('--no-sync', action='store_true', help='конфликт — отказ без синка базы')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    try:
        out = commit_pr_env(a.root, tuple(e for e in a.envs.split(',') if e), a.base,
                            a.title, a.body, sync_base=not a.no_sync, dry=a.dry)
    except RuntimeError as exc:
        print(f'ошибка: {exc}', file=sys.stderr)
        sys.exit(2)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    _cli()
