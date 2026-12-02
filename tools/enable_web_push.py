"""Add the isolated push adapter to a resolved deployment without touching existing server fixes."""
from pathlib import Path
import ast
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
app = root / 'bridge/app.py'
source = app.read_text(encoding='utf-8')
ast.parse(source)  # Never modify a checkout with unresolved merge markers.
if 'push_service = configure_push(' not in source:
    tree = ast.parse(source)
    target = 'auth' if 'auth = Auth(' in source else 'app'
    node = next(n for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == target for t in n.targets))
    lines = source.splitlines(keepends=True)
    lines.insert(node.end_lineno, '\nfrom push import configure_push\npush_service = configure_push(app, crm, engine, DB_PATH)\n')
    source = ''.join(lines)
    ast.parse(source)
    app.write_text(source, encoding='utf-8')
if 'auth = Auth(' in source:
    source = source.replace('configure_push(app, crm, engine, DB_PATH)', 'configure_push(app, crm, engine, DB_PATH, auth=auth)')
    ast.parse(source)
    app.write_text(source, encoding='utf-8')
engine = root / 'bridge/engine.py'
source = engine.read_text(encoding='utf-8')
tree = ast.parse(source)
store = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Store')
method = next(node for node in store.body if isinstance(node, ast.FunctionDef) and node.name == 'log')
lines = source.splitlines(keepends=True)
if 'on_event_created' not in ''.join(lines[method.lineno-1:method.end_lineno]):
    hook = '''        # The event/outbox transaction is committed before waking the delivery worker.
        callback = getattr(self, "on_event_created", None)
        if callback:
            try:
                callback()
            except Exception:
                log.exception("Could not wake push delivery worker")
'''
    lines.insert(method.end_lineno, hook)
    source = ''.join(lines)
    ast.parse(source)
    engine.write_text(source, encoding='utf-8')
html = root / 'bridge/static/chat.html'
source = html.read_text(encoding='utf-8')
if 'href="/entryx.webmanifest"' not in source:
    if '</head>' not in source:
        raise SystemExit('Cannot locate HTML head')
    source = source.replace('</head>', '<link rel="manifest" href="/entryx.webmanifest" crossorigin="use-credentials">\n<meta name="apple-mobile-web-app-capable" content="yes">\n</head>')
    html.write_text(source, encoding='utf-8')
if 'src="/push-client.js"' not in source:
    if '</body>' not in source:
        raise SystemExit('Cannot locate HTML body')
    html.write_text(source.replace('</body>', '<script src="/push-client.js" defer></script>\n</body>'), encoding='utf-8')
print('Web push adapter installed; existing backend and frontend logic retained')
