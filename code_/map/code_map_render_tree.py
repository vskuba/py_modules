"""
Дерево файлов схемы — где лежит код и что каждый файл делает; кликабельно.

Слева на странице — дерево разобранных файлов (папки сворачиваются). У файла — число его
действий и цветная точка худшей находки; файлы без действий серые: код там есть, но мира
не трогает. Клик по файлу — карточка: функции, действия со строками, находки, сценарии,
через которые он проходит; сценарии с этим файлом подсвечены, остальные приглушены.
Строка — ссылка «открыть в IDE»: встроенный сервер JetBrains (`localhost:63342/api/file`)
открывает файл на строке, если IDE запущена.

Данные для карточек едут в страницу JSON-ом (`code_map_render_tree_index`), разметку дерева
строит `code_map_render_tree_html`, поведение — `CODE_MAP_RENDER_TREE_JS`.
"""
import html
import json
from pathlib import Path

CODE_MAP_RENDER_TREE_IDE = 'http://localhost:63342/api/file'
# Действия, которые карточка файла показывает (ключи — только переданные между сценариями).
CODE_MAP_RENDER_TREE_KINDS = ('external', 'db', 'queue', 'throw', 'drop', 'key')
_LEVEL_ORDER = ('crit', 'warn', 'minor')


def code_map_render_tree_index(model: dict, findings: list, funcs: list, files: list, root: str) -> dict:
    """
    Карточки файлов: {'root', 'ide', 'files': {путь: {'funcs', 'steps', 'findings', 'scenarios', 'worst'}}}.

    Args:
        funcs: функции из фактов (`code_map_parse`) — имя и строка объявления.
        files: все разобранные файлы — и те, где действий нет.
        root: общий корень; пути в карточках — относительно него.
    """
    shared = model.get('keys') or {}
    cards = {_rel(path, root): {'funcs': [], 'steps': [], 'findings': [], 'scenarios': [], 'worst': ''}
             for path in files}
    for func in funcs:
        card = cards.setdefault(_rel(func['file'], root), _blank())
        card['funcs'].append({'name': func['name'], 'cls': func['cls'], 'line': func['line']})
    for index, scenario in enumerate(model['scenarios']):
        seen = set()
        for step in scenario['steps']:
            if step['kind'] not in CODE_MAP_RENDER_TREE_KINDS or (step['kind'] == 'key' and step['label'] not in shared):
                continue
            card = cards.setdefault(_rel(step['file'], root), _blank())
            if index not in card['scenarios']:
                card['scenarios'].append(index)
            mark = (step['line'], step['kind'], step['label'], step.get('op') or '')
            if mark in seen or any((row['line'], row['kind'], row['label'], row['op']) == mark for row in card['steps']):
                continue
            seen.add(mark)
            card['steps'].append({'line': step['line'], 'kind': step['kind'], 'label': step['label'],
                                  'op': step.get('op', ''), 'via': step['via'].split('::')[-1]})
    for item in findings:
        card = cards.setdefault(_rel(item['file'], root), _blank())
        card['findings'].append({'level': item['level'], 'text': item['text'], 'line': item['line']})
        if not card['worst'] or _LEVEL_ORDER.index(item['level']) < _LEVEL_ORDER.index(card['worst']):
            card['worst'] = item['level']
    for card in cards.values():
        card['steps'].sort(key=lambda row: row['line'])
        card['funcs'].sort(key=lambda row: row['line'])
    return {'root': str(Path(root).resolve()) if root else '', 'ide': CODE_MAP_RENDER_TREE_IDE,
            'scenarios': [scenario['label'] for scenario in model['scenarios']], 'files': cards,
            'dirs': _code_map_render_tree_dirs(cards)}


def _code_map_render_tree_dirs(cards: dict) -> dict:
    """Карточки папок: файлы под папкой, их находки и сценарии — сумма карточек файлов."""
    dirs = {}
    for path, card in cards.items():
        parts = Path(path).parts[:-1]
        for depth in range(len(parts) + 1):
            prefix = '/'.join(parts[:depth])
            item = dirs.setdefault(prefix, {'files': [], 'findings': [], 'scenarios': [], 'worst': ''})
            item['files'].append({'path': path, 'acts': len(card['steps']), 'worst': card['worst']})
            item['findings'] += [dict(found, file=path) for found in card['findings']]
            item['scenarios'] += [index for index in card['scenarios'] if index not in item['scenarios']]
            if card['worst'] and (not item['worst']
                                  or _LEVEL_ORDER.index(card['worst']) < _LEVEL_ORDER.index(item['worst'])):
                item['worst'] = card['worst']
    return dirs


def code_map_render_tree_html(index: dict, name: str) -> str:
    """Разметка дерева: вложенные `<ul>`, папки — кнопки-переключатели, файлы — кнопки карточки."""
    tree = {}
    for path in sorted(index['files']):
        node = tree
        for part in Path(path).parts[:-1]:
            node = node.setdefault(part + '/', {})
        node[Path(path).name] = path
    return (f'<aside class="tree" aria-label="Файлы"><button type="button" class="node tree-root" data-dir-path="">'
            f'<span class="name">{html.escape(name)}/</span></button>'
            f'{_code_map_render_tree_ul(tree, index["files"], "")}</aside>')


def _code_map_render_tree_ul(node: dict, cards: dict, prefix: str) -> str:
    items = []
    dirs = sorted((key, value) for key, value in node.items() if isinstance(value, dict))
    leaves = sorted((key, value) for key, value in node.items() if not isinstance(value, dict))
    for key, child in dirs:
        path = (prefix + '/' if prefix else '') + key.rstrip('/')
        items.append(f'<li class="dir"><button type="button" class="node" data-dir-path="{html.escape(path)}" '
                     f'title="{html.escape(path)}/"><span class="twisty" data-toggle aria-label="свернуть">▾</span>'
                     f'<span class="name">{html.escape(key)}</span></button>'
                     f'{_code_map_render_tree_ul(child, cards, path)}</li>')
    for key, path in leaves:
        card = cards[path]
        acts = len(card['steps'])
        dot = f'<span class="dot {card["worst"]}"></span>' if card['worst'] else ''
        badge = f'<span class="acts">{acts}</span>' if acts else ''
        quiet = '' if acts or card['findings'] else ' quiet'
        items.append(f'<li><button type="button" class="node file{quiet}" data-file="{html.escape(path)}" '
                     f'title="{html.escape(path)}"><span class="name">{html.escape(key)}</span>{badge}{dot}</button></li>')
    return '<ul>' + ''.join(items) + '</ul>'


def _blank() -> dict:
    return {'funcs': [], 'steps': [], 'findings': [], 'scenarios': [], 'worst': ''}


def _rel(path: str, root: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve())) if root else path
    except ValueError:
        return path


CODE_MAP_RENDER_TREE_CSS = '''
.layout { display:grid; grid-template-columns:minmax(220px, 300px) minmax(0, 1fr); gap:20px; max-width:1500px;
  margin:0 auto; align-items:start; }
.tree { position:sticky; top:12px; max-height:calc(100vh - 24px); overflow:auto; background:var(--panel);
  border:1px solid var(--line); border-radius:8px; padding:12px 8px; font:13px/1.45 ui-monospace, monospace; }
.tree ul { list-style:none; margin:0; padding-left:14px; border-left:1px solid var(--line); }
.tree > ul { border-left:0; padding-left:6px; }
.tree li.closed > ul { display:none; }
.tree .node { all:unset; box-sizing:border-box; cursor:pointer; display:flex; align-items:center; gap:6px;
  padding:2px 6px; border-radius:4px; width:100%; min-width:0; }
.tree .name { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.tree .node:hover, .tree .node:focus-visible { background:var(--hover); outline:none; }
.tree .node.sel { background:var(--sel); }
.tree .twisty { color:var(--muted); width:12px; flex:none; text-align:center; }
.tree .twisty:hover { color:var(--fg); }
.tree-root { font-weight:600; }
.logic { overflow-x:auto; margin-top:12px; padding:8px; border:1px solid var(--line); border-radius:6px; }
.logic svg { max-width:none !important; height:auto; }
.tree .quiet { color:var(--muted); }
.acts { margin-left:auto; font-size:11px; color:var(--muted); }
.dot { width:8px; height:8px; border-radius:50%; flex:none; }
.dot.crit { background:var(--crit); } .dot.warn { background:var(--warn); } .dot.minor { background:var(--minor); }
#file-card { border-color:var(--accent); }
#file-card h2 { font-family:ui-monospace, monospace; font-size:16px; word-break:break-all; }
#file-card .grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:14px; margin-top:10px; }
#file-card h3 { margin:0 0 6px; font-size:13px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); }
#file-card ul { margin:0; padding-left:18px; } #file-card li { margin:2px 0; overflow-wrap:anywhere; }
#file-card .grid > div { min-width:0; }
.ln { font-family:ui-monospace, monospace; font-size:12px; color:var(--accent); text-decoration:none; }
.ln:hover { text-decoration:underline; }
.kind { font:600 11px ui-monospace, monospace; color:var(--muted); }
section.dim { opacity:.35; } section.hit { box-shadow:0 0 0 2px var(--accent); }
.close { float:right; cursor:pointer; background:none; border:1px solid var(--line); color:var(--fg);
  border-radius:4px; padding:2px 8px; }
@media (max-width: 760px) { .layout { grid-template-columns:1fr; } .tree { position:static; max-height:40vh; } }
'''

CODE_MAP_RENDER_TREE_JS = '''
(function () {
  var el = document.getElementById('code-map-data');
  if (!el) { return; }
  var data = JSON.parse(el.textContent), card = document.getElementById('file-card'), seq = 0;
  var KIND = {external: 'чужая система', db: 'запись', queue: 'очередь', 'throw': 'исключение',
              drop: 'проверка выброшена', key: 'ключ'};
  var LEVEL = {crit: 'дефект', warn: 'риск', minor: 'мелочь'};
  function esc(text) { var d = document.createElement('div'); d.textContent = String(text); return d.innerHTML; }
  function link(path, line) {
    var file = data.root ? data.root + '/' + path : path;
    return '<a class="ln" target="_blank" rel="noopener" title="открыть в IDE" href="' + data.ide + '?file=' +
      encodeURIComponent(file) + '&line=' + line + '">:' + line + '</a>';
  }
  function list(rows, fn) { return rows.length ? '<ul>' + rows.map(fn).join('') + '</ul>' : '<p class="sub">нет</p>'; }
  // Mermaid: в артефакте его даёт страница, в отдельном файле — наш скрипт; нет — грузим сами.
  function mermaidReady() {
    return new Promise(function (ok, fail) {
      if (window.mermaid && window.mermaid.render) { ok(window.mermaid); return; }
      var s = document.createElement('script');
      s.src = data.mermaid;
      s.onload = function () { window.mermaid.initialize({startOnLoad: false}); ok(window.mermaid); };
      s.onerror = fail;
      document.head.appendChild(s);
    });
  }
  function draw(box, text) {
    if (!text) { box.innerHTML = '<p class="sub">логики нет — в файле нет функций</p>'; return; }
    box.textContent = 'рисую схему…';
    mermaidReady().then(function (m) { return m.render('code-map-logic-' + (++seq), text); })
      .then(function (out) {
        box.innerHTML = out.svg;
        // Mermaid ставит width=100%: схема ужимается под карточку и текст мельчает. Натуральная
        // ширина из viewBox — схема в свою величину, шире карточки — прокрутка.
        var svg = box.querySelector('svg'), vb = svg && svg.viewBox && svg.viewBox.baseVal;
        if (vb && vb.width) { svg.setAttribute('width', vb.width); svg.style.width = vb.width + 'px'; }
      })
      .catch(function (e) { box.innerHTML = '<p class="sub">схему не нарисовать: ' + esc(e && e.message || e) + '</p><pre class="mono">' + esc(text) + '</pre>'; });
  }
  function mark(button, scenarios) {
    document.querySelectorAll('.tree .sel').forEach(function (n) { n.classList.remove('sel'); });
    button.classList.add('sel');
    document.querySelectorAll('section[data-sc]').forEach(function (s) {
      var on = scenarios.indexOf(Number(s.dataset.sc)) >= 0;
      s.classList.toggle('hit', on); s.classList.toggle('dim', !on);
    });
  }
  function reset() {
    card.hidden = true;
    document.querySelectorAll('.tree .sel').forEach(function (n) { n.classList.remove('sel'); });
    document.querySelectorAll('section[data-sc]').forEach(function (s) { s.classList.remove('dim', 'hit'); });
  }
  function scenarios(rows) {
    return list(rows, function (i) { return '<li><a class="ln" href="#sc-' + i + '">' + esc(data.scenarios[i]) + '</a></li>'; });
  }
  function open(head, sub, text, grid) {
    card.innerHTML = '<button type="button" class="close">закрыть</button><h2>' + esc(head) + '</h2>' +
      '<p class="sub">' + sub + '</p><div class="logic"></div><div class="grid">' + grid + '</div>';
    card.hidden = false;
    card.querySelector('.close').addEventListener('click', reset);
    draw(card.querySelector('.logic'), text);
    card.scrollIntoView({behavior: 'smooth', block: 'start'});
  }
  function showFile(path, button) {
    var info = data.files[path];
    if (!info) { return; }
    mark(button, info.scenarios);
    open(path, 'Логика файла: функции (▶ — вход) и что каждая делает. Пунктир — чужой файл.', info.logic,
      '<div><h3>Сценарии через файл</h3>' + scenarios(info.scenarios) + '</div>' +
      '<div><h3>Действия</h3>' + list(info.steps, function (s) {
        return '<li><span class="kind">' + esc(KIND[s.kind] || s.kind) + (s.op ? ' · ' + (s.op === 'write' ?
          'пишет' : 'читает') : '') + '</span> ' + esc(s.label) + ' ' + link(path, s.line) +
          ' <span class="sub">' + esc(s.via) + '</span></li>'; }) + '</div>' +
      '<div><h3>Находки</h3>' + list(info.findings, function (f) {
        return '<li><span class="pill ' + f.level + '">' + LEVEL[f.level] + '</span> ' + esc(f.text) + ' ' +
          link(path, f.line) + '</li>'; }) + '</div>' +
      '<div><h3>Функции</h3>' + list(info.funcs, function (f) {
        return '<li>' + esc((f.cls ? f.cls + '.' : '') + f.name) + ' ' + link(path, f.line) + '</li>'; }) + '</div>');
  }
  function showDir(prefix, button) {
    var info = data.dirs[prefix];
    if (!info) { return; }
    mark(button, info.scenarios);
    open((prefix || 'весь код') + '/', 'Логика папки: файлы (▶ — есть вход), вызовы между ними и выходы наружу.',
      info.logic,
      '<div><h3>Сценарии</h3>' + scenarios(info.scenarios) + '</div>' +
      '<div><h3>Файлы</h3>' + list(info.files, function (f) {
        return '<li><a class="ln" href="#" data-open="' + esc(f.path) + '">' + esc(f.path) + '</a>' +
          (f.acts ? ' <span class="sub">' + f.acts + '</span>' : '') + '</li>'; }) + '</div>' +
      '<div><h3>Находки</h3>' + list(info.findings, function (f) {
        return '<li><span class="pill ' + f.level + '">' + LEVEL[f.level] + '</span> ' + esc(f.text) + ' ' +
          esc(f.file) + link(f.file, f.line) + '</li>'; }) + '</div>');
    card.querySelectorAll('[data-open]').forEach(function (a) {
      a.addEventListener('click', function (e) {
        e.preventDefault();
        var b = document.querySelector('.tree [data-file="' + a.dataset.open.replace(/"/g, '') + '"]');
        if (b) { showFile(a.dataset.open, b); }
      });
    });
  }
  document.querySelectorAll('.tree [data-dir-path]').forEach(function (b) {
    b.addEventListener('click', function (e) {
      if (e.target.hasAttribute('data-toggle')) {
        var li = b.parentElement, closed = li.classList.toggle('closed');
        e.target.textContent = closed ? '▸' : '▾';
        return;
      }
      showDir(b.dataset.dirPath, b);
    });
  });
  document.querySelectorAll('.tree [data-file]').forEach(function (b) {
    b.addEventListener('click', function () { showFile(b.dataset.file, b); });
  });
})();
'''
