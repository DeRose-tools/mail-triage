"""Loopback-only setup wizard. No mailbox bodies are read during setup."""
import hmac
import json
import os
import secrets
import shutil
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .bridge import MailBridge
from .common import TriageError, require, short_error
from .config import folder_role
from .installation import configure, find_client, launch


def resource_root():
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))


def bundled_app():
    if not getattr(sys, 'frozen', False): return None
    return next((p for p in Path(sys.executable).parents if p.suffix == '.app'), None)


def install_app(app, home):
    target = Path(home)/'Applications/Mail Triage.app'
    if app.resolve() == target.resolve(): return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent/('.mail-triage-new-' + uuid.uuid4().hex + '.app')
    backup = target.parent/('.mail-triage-backup-' + uuid.uuid4().hex + '.app')
    try:
        shutil.copytree(app, temporary, symlinks=True)
        if target.exists(): target.rename(backup)
        try: temporary.rename(target)
        except BaseException:
            if backup.exists(): backup.rename(target)
            raise
    finally:
        if temporary.exists(): shutil.rmtree(temporary)
    return target


class Wizard:
    def __init__(self, home=None, bridge=None):
        self.home = Path(home or Path.home()).expanduser().resolve()
        app = bundled_app()
        self.bridge = bridge or MailBridge(str(app/'Contents/Resources/bin/mail-bridge') if app else None)
        self.token = secrets.token_urlsafe(32)
        self.inventory = None
        self.result = None

    def inventory_read(self):
        accounts = self.bridge.call('accounts').get('accounts')
        folders = self.bridge.call('mailboxes').get('mailboxes')
        require(isinstance(accounts, list) and isinstance(folders, list), 'Invalid account discovery result.')
        accounts = [a for a in accounts if a.get('enabled', True) and a.get('email_addresses')]
        self.inventory = {'accounts': accounts, 'mailboxes': folders}
        return {'ok':True, **self.inventory, 'clients': {name:bool(find_client(name)) for name in ('claude','codex')},
                'roles': {f['account_id']+':'+f['path']:folder_role(f['path'], {}) for f in folders}}

    def install(self, args):
        require(self.inventory is not None, 'Read accounts first.')
        require(isinstance(args, dict) and not set(args).difference({'selected_ids','clients','language','time_zone','workers','folder_overrides','initial_days'}), 'Invalid setup fields.')
        app = bundled_app()
        if app:
            installed = install_app(app, self.home)
            command = installed/'Contents/Resources/engine/mail-triage-engine'
            arguments = ['mcp']; bridge = installed/'Contents/Resources/bin/mail-bridge'
        else:
            command = Path(sys.executable); arguments = [str(resource_root()/'triage_entry.py'),'mcp']; bridge = Path(self.bridge.binary)
        self.result = configure(self.home, self.inventory, args.get('selected_ids'), args.get('clients'), args.get('language'), args.get('time_zone'), command, arguments, bridge,
                                args.get('workers',3), args.get('folder_overrides'), initial_days=args.get('initial_days',30))
        return self.result


def make_server(wizard, port=0):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass  # URLs contain a local setup token.

        def allowed_host(self):
            return self.headers.get('Host') == '127.0.0.1:%d' % self.server.server_port

        def send(self, code, content, mime='application/json'):
            body = content.encode('utf-8') if isinstance(content,str) else content
            self.send_response(code)
            self.send_header('Content-Type', mime+'; charset=utf-8')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'nonce-%s'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'" % wizard.token)
            self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path != '/' or not self.allowed_host(): return self.send(404,'{}')
            token = parse_qs(parsed.query).get('token',[''])[0]
            if not hmac.compare_digest(token,wizard.token): return self.send(403,'{}')
            page = (resource_root()/'assets/setup.html').read_text()
            return self.send(200,page.replace('__NONCE__',wizard.token),'text/html')

        def do_POST(self):
            origin = 'http://127.0.0.1:%d' % self.server.server_port
            if not self.allowed_host() or self.headers.get('Origin') != origin or not hmac.compare_digest(self.headers.get('X-Setup-Token',''),wizard.token):
                return self.send(403,'{}')
            length = self.headers.get('Content-Length','')
            if not length.isdecimal() or not 0 < int(length) <= 100000 or self.headers.get('Content-Type') != 'application/json': return self.send(400,'{}')
            try:
                args = json.loads(self.rfile.read(int(length)))
                if self.path == '/api/inventory': result = wizard.inventory_read()
                elif self.path == '/api/install': result = wizard.install(args)
                elif self.path == '/api/report':
                    from .api import Application
                    workspace = wizard.home/'Library/Application Support/MailTriage/Workspace'
                    require((workspace/'setup-state.json').is_file(), 'Finish setup first.')
                    app = Application(root=workspace, config_path=workspace/'configuration.json', db_path=workspace/'data/mail.db')
                    try: result = app.call('report', {'open_browser': True})
                    finally: app.close()
                elif self.path == '/api/launch':
                    require(wizard.result is not None, 'Finish setup first.')
                    require(args.get('client') in wizard.result['clients'], 'This client was not selected during setup.')
                    result = launch(args.get('client'), wizard.result['workspace'])
                elif self.path == '/api/quit':
                    result = {'ok':True}; threading.Thread(target=self.server.shutdown, daemon=True).start()
                else: return self.send(404,'{}')
                self.send(200,json.dumps(result,ensure_ascii=False))
            except Exception as exc:
                self.send(400,json.dumps({'ok':False,'error':short_error(exc)},ensure_ascii=False))
    return HTTPServer(('127.0.0.1',port), Handler)


def serve_setup(home=None, bridge=None, browser=True, port=0):
    wizard = Wizard(home,bridge); server = make_server(wizard,port)
    url = 'http://127.0.0.1:%d/?token=%s' % (server.server_port,wizard.token)
    print(json.dumps({'setup_url':url}),flush=True)
    if browser: webbrowser.open(url)
    shutdown_timer = threading.Timer(3600, server.shutdown); shutdown_timer.daemon = True; shutdown_timer.start()
    try: server.serve_forever()
    finally:
        shutdown_timer.cancel(); server.server_close()
