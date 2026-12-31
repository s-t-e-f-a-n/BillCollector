"""Exercise the shipped Bourse Direct recipe against a loopback portal."""

import hashlib
import io
import shutil
import sqlite3
import threading
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import yaml
from pypdf import PdfWriter

from billcollector import config, downloads, pacing, recipes, runner
from billcollector.db import Database
from billcollector.variables import DateContext

pytestmark = pytest.mark.usefixtures('local_portal_policy')


def original(generation=0, correction=False):
    writer = PdfWriter()
    writer.add_blank_page(200 if correction else 100, 100)
    writer.add_metadata({'/CreationDate': str(generation)})
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    shipped = Path(__file__).resolve().parents[1] / "apps" / "recipes_playwright"
    source = tmp_path / "recipes"
    source.mkdir()
    for name in (
        "bourse_direct_adapter.py",
        "recipe-pw__bourse_direct.yaml",
        "recipe-pw-schema.yaml",
    ):
        shutil.copyfile(shipped / name, source / name)
    (source / "bourse_direct_adapter.py").chmod(0o644)
    monkeypatch.setattr(config, "RECIPE_DIR", source)
    text = (source / 'recipe-pw__bourse_direct.yaml').read_text()
    state = {'mode': 'totp', 'posts': [], 'reads': [], 'pdfs': [], 'fault': None,
             'empty': False, 'generation': 0, 'correction': False, 'months': [],
             'final_sessions': 0, 'otp_calls': 0, 'results': [], 'reservations': [],
             'periods': ['20251231', '20251128'], 'statement_posts': [], 'statement_pdfs': []}
    db_path = tmp_path / 'proof.db'

    class Portal(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, body, *, cookie=False):
            self.send_response(200)
            self.send_header('Content-Type', 'application/pdf' if isinstance(body, bytes) else 'text/html; charset=utf-8')
            if cookie:
                self.send_header('Set-Cookie', 'session=synthetic; Path=/; Max-Age=3600')
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else body.encode())

        def final(self):
            state['final_sessions'] += 1
            return ('<a href="/fr/deconnexion">Logout</a>'
                    '<a href="/fr/page/avis-operes">Notices</a>'
                    '<a href="/fr/page/releves">Statements</a>')

        def statement_list(self, account, selected):
            labels = {'20251231': 'Décembre 2025', '20251128': 'Novembre 2025', '20251031': 'Octobre 2025'}
            options = ''.join(
                f'<option value="{index}" {"selected" if index == selected else ""}>{labels[day]}</option>'
                for index, day in enumerate(state['periods'], 1))
            day = state['periods'][selected - 1]
            if state['fault'] == 'statement_period':
                day = state['periods'][0]
            url = urlencode({'nc': account, 'dt': day, 'type': 'RE'})
            popup = f'<a href="javascript:ouvrePopup(\'releveCompte.php?{url}\',\'encours\')">Relevé de compte</a>'
            if state['fault'] == 'statement_link_ambiguous':
                popup *= 2
            return f'''<form id="frmCompte" method="get"><select id="nc" name="nc">
              <option value="51" {'selected' if account == '51' else ''}>Holder (Compte PEA)</option>
              <option value="52" {'selected' if account == '52' else ''}>Holder (Compte PEA-PME)</option>
              </select></form>
              <form id="frmRlv" name="frmRlv" action="?" method="post"><input type="hidden" name="nc" value="{account}">
              <select name="RlvCombo" onchange="document.frmRlv.submit();">{options}</select></form>
              {popup}
              <a href="javascript:ouvrePopup('releveTitres.php?{url}','encours')">Relevé de titres</a>'''

        def do_POST(self):
            body = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
            if urlsplit(self.path).path == '/priv/new/releves.php':
                state['statement_posts'].append(body)
                if 'session=synthetic' not in self.headers.get('Cookie', ''):
                    self.send_error(403)
                    return
                self.respond(self.statement_list(body['nc'][0], int(body['RlvCombo'][0])))
                return
            state['posts'].append(self.path)
            with sqlite3.connect(db_path) as conn:
                state['reservations'].append(conn.execute('SELECT login_pending_run_id FROM Task').fetchone()[0])
            if self.path == '/password':
                if body != {'username': ['invented'], 'password': ['invented']}:
                    self.send_error(403)
                    return
                if state['mode'] == 'password':
                    self.respond(self.final(), cookie=True)
                elif state['mode'] == 'without_chooser':
                    self.otp()
                else:
                    self.respond('<ul id="list-system"><li><a href="/otp"><img title="TOTP"></a></li></ul>')
            elif self.path == '/otp-submit':
                if body != {'otp': ['123456']}:
                    self.send_error(403)
                    return
                if state['fault'] == 'finalization':
                    self.respond('<p>OTP accepted but final session absent</p>')
                else:
                    self.respond(self.final(), cookie=True)
            else:
                self.send_error(403)

        def do_GET(self):
            path = urlsplit(self.path)
            query = parse_qs(path.query)
            if path.path == '/fr/login':
                if state['mode'] == 'session' or 'session=synthetic' in self.headers.get('Cookie', ''):
                    self.respond(self.final(), cookie=True)
                elif state['mode'] == 'direct_otp':
                    self.otp()
                else:
                    self.respond('<form action="/password" method="post">'
                                 '<input name="username" id="bd_auth_login_type_login">'
                                 '<input name="password" type="password" id="bd_auth_login_type_password">'
                                 '<button>Sign in</button></form>')
            elif path.path == '/otp':
                self.otp()
            elif 'session=synthetic' not in self.headers.get('Cookie', ''):
                self.send_error(403)
            elif path.path == '/fr/page/avis-operes':
                self.respond(self.final() + '<iframe src="/priv/new/avis-operes.php"></iframe>')
            elif path.path == '/fr/page/releves':
                self.respond('<iframe src="/priv/new/releves.php"></iframe>')
            elif path.path == '/priv/new/releves.php':
                self.respond(self.statement_list(query.get('nc', ['51'])[0], 1))
            elif path.path == '/priv/new/releveCompte.php':
                if query.get('pdf') == ['1']:
                    data = original(state['generation'], state['correction'] and query['dt'] == ['20251128'])
                    state['statement_pdfs'].append((self.path, data))
                    self.respond(data)
                else:
                    query.update(trash=['/avis.pdf'], pdf=['1'])
                    if state['fault'] == 'statement_pdf_account':
                        query['nc'] = ['99']
                    if state['fault'] == 'statement_pdf_family':
                        query['type'] = ['RT']
                    url = 'releveCompte.php?' + urlencode({k: v[0] for k, v in query.items()})
                    self.respond(f'<a href="{url}">Format PDF</a>')
            elif path.path == '/priv/new/avis-operes.php':
                year, month = int(query.get('year', ['2026'])[0]), int(query.get('month', ['1'])[0])
                nc = query.get('nc', ['42'])[0]
                if state['fault'] == 'account':
                    nc = '99'
                state['months'].append((year, month, nc))
                previous = (year - 1, 12) if month == 1 else (year, month - 1)
                target = '/priv/new/avis-operes.php?' + urlencode({'nc': nc, 'year': previous[0], 'month': previous[1]})
                links = ''
                if state['empty']:
                    links = "Vous n'avez pas effectué d'opération ce mois-ci."
                elif state['fault'] != 'missing_empty':
                    for day in (2, 4):
                        url = 'releveOpe.php?' + urlencode({'nc': nc, 'type': 'RO', 'year': year, 'month': month, 'day': day, 'trash': '/avis.pdf'})
                        links += f'<a class="linkE" href="javascript:ouvrePopup(\'{url}\')">{day}</a>'
                self.respond(f'''<script>function MoisPrecedent(){{location.href={target!r}}}</script>
                <form method="get"><select id="nc" name="nc">
                <option value="42" {'selected' if nc == '42' else ''}>Holder (Compte PEA)</option>
                <option value="43" {'selected' if nc == '43' else ''}>Holder (Compte PEA-PME)</option>
                </select></form><a title="Mois précédent" href="javascript:MoisPrecedent('RO',{nc},{month},{year})">Previous</a>{links}''')
            elif path.path == '/priv/new/releveOpe.php':
                state['reads'].append(self.path)
                if query.get('pdf') == ['1']:
                    data = original(state['generation'], state['correction'] and query['day'] == ['2'])
                    state['pdfs'].append((self.path, data))
                    self.respond(data)
                else:
                    query['pdf'] = ['1']
                    if state['fault'] == 'pdf_account':
                        query['nc'] = ['99']
                    url = '/priv/new/releveOpe.php?' + urlencode({k: v[0] for k, v in query.items()})
                    self.respond('missing' if state['fault'] == 'pdf_missing' else f'<a href="{url}">Format PDF</a>')
            else:
                self.send_error(404)

        def otp(self):
            self.respond('''<input type="radio" id="distrusted"><div class="code-input react-code-input">
            <input oninput="if(this.value.length===6 && document.querySelector('#distrusted').checked){
            const f=document.createElement('form');f.method='post';f.action='/otp-submit';
            const i=document.createElement('input');i.name='otp';i.value=this.value;f.append(i);
            document.body.append(f);f.submit();}"></div>''')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Portal)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    path = tmp_path / 'candidate.yaml'
    # Only the public entry origin changes. Adapter source is byte-identical.
    source_text = text.replace('https://www.boursedirect.fr', origin)
    path.write_text(source_text)
    monkeypatch.setattr(config, 'DB_FILE', db_path)
    monkeypatch.setattr(config, 'RUN_DIR', tmp_path / 'runs')
    clock = {'now': 1_000_000, 'sleeps': []}

    def clock_fn():
        return clock['now']

    def fake_sleep(milliseconds):
        clock['sleeps'].append(milliseconds)
        clock['now'] += milliseconds

    real_pacer = pacing.RequestPacer

    def make_pacer(database, *, clock=None, sleeper=None):
        return real_pacer(database, clock=clock_fn, sleeper=fake_sleep)

    monkeypatch.setattr(pacing, 'RequestPacer', make_pacer)
    monkeypatch.setattr(config, 'PROFILE_ROOT', tmp_path / 'profiles')
    monkeypatch.setattr(config, 'DOWNLOAD_DIR', tmp_path / 'downloads')
    monkeypatch.setattr(config, 'LOG_DIR', tmp_path / 'logs')
    monkeypatch.setattr(runner.display, 'allocate_display', lambda *_a: (99, 5999))
    monkeypatch.setattr(runner.display, 'release_display', lambda *_a: None)
    monkeypatch.setattr(runner, '_start_display_stack', lambda *_a: [])
    monkeypatch.setattr(runner.display, 'stop_display_stack', lambda *_a: None)
    monkeypatch.setattr(runner, '_vault_preflight', lambda *_a: {
        'user': 'invented', 'password': 'invented', 'otp': None,
        'item_id': 'synthetic-item', 'url': origin, 'urls': [origin],
    })
    monkeypatch.setattr(runner, 'pause_loop', lambda *_a, **_k: 'cancel')
    monkeypatch.setattr(downloads, 'CONSUMERS', [])

    def totp(*_a):
        state['otp_calls'] += 1
        return '{"data":{"data":"123456"}}'

    monkeypatch.setattr(runner, 'get_totp', totp)

    def launch(ctx, p):
        ctx.context = p.chromium.launch_persistent_context(str(tmp_path / 'profile'), headless=True, service_workers='block')
        ctx.context.route('**/*', lambda route: route.continue_() if urlsplit(route.request.url).netloc == urlsplit(origin).netloc else route.abort())
        ctx.page = ctx.context.new_page()
        ctx.bcs.page = ctx.page

    monkeypatch.setattr(runner, '_launch_browser', launch)
    db = Database(db_path)
    db.set_setting('download_dir', str(tmp_path / 'downloads'))
    task = db.create_task('bourse_direct', 'synthetic', recipe_file=str(path))
    db.close()

    capture = DateContext.capture

    def run(start=date(2026, 1, 1), *, collect_statements=False, **options):
        if collect_statements is not None:
            options['collect_statements'] = collect_statements
        if options:
            data = yaml.safe_load(source_text)
            data['services'][0]['steps'][-1]['methods'][0]['arguments'][0].update(options)
            path.write_text(yaml.safe_dump(data, sort_keys=False))
        else:
            path.write_text(source_text)
        monkeypatch.setattr(runner.DateContext, 'capture',
                            lambda window, override: capture(window, override, instant=datetime(2026, 1, 15, tzinfo=UTC)))
        result = runner.run_task(task, date_from=start.isoformat() if start else None)
        db = Database(db_path)
        try:
            rows = [dict(row) for row in db.conn.execute('SELECT * FROM Download')]
            runs = [dict(row) for row in db.conn.execute('SELECT * FROM Run')]
            if result:
                print('FAILURE', [(r['step_number'], r['error']) for r in db.conn.execute('SELECT * FROM PageStatus')])
            return result, rows, runs
        finally:
            db.close()

    state.update(run=run, path=path, db_path=db_path, pacing_clock=clock)
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_actual_yaml_password_totp_repeat_correction(lab):
    for generation, correction, expected_new in [(0, False, 2), (1, False, 2), (2, True, 3)]:
        lab.update(generation=generation, correction=correction)
        result, rows, runs = lab['run']()
        assert result == 0
        assert sum(r['duplicate_of_id'] is None for r in rows) == expected_new
        assert runs[-1]['result'] == 'success'
    assert lab['posts'] == ['/password', '/otp-submit']
    assert lab['otp_calls'] == 1
    assert all(lab['reservations'])
    assert len(lab['pdfs']) == 6
    for row, (_, body) in zip(rows, lab['pdfs'], strict=True):
        # Duplicates may point at an earlier original; its recorded raw hash stays exact.
        assert row['sha256'] == hashlib.sha256(body).hexdigest()
        if row['duplicate_of_id'] is None:
            assert Path(row['saved_path']).read_bytes() == body


def test_actual_yaml_uses_shared_login_and_document_slots(lab, monkeypatch):
    monkeypatch.setenv(pacing.ENV_KEYS['document'], '7')
    result, _rows, _runs = lab['run']()
    sleeps = lab['pacing_clock']['sleeps']
    assert result == 0
    assert sleeps[:4] == [60_000, 60_000, 60_000, 60_000]
    assert len(sleeps) > 4
    assert all(milliseconds == 7_000 for milliseconds in sleeps[4:])
    db = Database(lab['db_path'])
    try:
        assert db.get_request_clock('bourse_direct', 'login') == 1_240_000
        assert db.get_request_clock('bourse_direct', 'document') > 1_240_000
    finally:
        db.close()


def test_actual_yaml_offers_full_statement_history_and_preserves_notices(lab):
    data = yaml.safe_load(lab['path'].read_text())
    assert data['services'][0]['steps'][-1]['methods'][0]['arguments'][0]['collect_statements']
    assert lab['run']()[0] == 0
    notices = lab['pdfs'].copy()

    for generation, correction, total in [(0, False, 2), (1, False, 2), (2, True, 4)]:
        if correction:
            lab['periods'].append('20251031')
        lab.update(generation=generation, correction=correction)
        result, rows, runs = lab['run'](collect_statements=None)
        assert result == 0 and runs[-1]['result'] == 'success'
        statements = [row for row in rows if row['filename'].startswith('BourseDirect_Statement_')]
        assert sum(row['duplicate_of_id'] is None for row in statements) == total
        assert len({row['task_id'] for row in rows}) == 1
        for row, (_, body) in zip(statements, lab['statement_pdfs'], strict=True):
            assert row['sha256'] == hashlib.sha256(body).hexdigest()
            if row['duplicate_of_id'] is None:
                assert Path(row['saved_path']).read_bytes() == body

    assert lab['pdfs'][2:4] == notices
    assert lab['posts'] == ['/password', '/otp-submit']
    assert lab['statement_posts'] == [
        {'nc': ['51'], 'RlvCombo': [position]} for position in ('2', '2', '2', '3')]
    assert any('2025-11_2025-11-28.pdf' in row['filename'] for row in statements)


@pytest.mark.parametrize('fault', [
    'statement_period', 'statement_pdf_account', 'statement_pdf_family', 'statement_link_ambiguous',
])
def test_actual_yaml_rejects_unproven_statement(fault, lab):
    lab.update(mode='session', fault=fault)
    assert lab['run'](collect_statements=True)[0] == 1
    assert len(lab['statement_pdfs']) == (1 if fault == 'statement_period' else 0)


def test_actual_yaml_maps_statement_account_separately(lab):
    lab['mode'] = 'session'
    assert lab['run'](account_type='PEA-PME', collect_statements=True)[0] == 0
    assert all('nc=43' in url for url, _ in lab['pdfs'])
    assert all('nc=52' in url for url, _ in lab['statement_pdfs'])


def test_actual_yaml_stored_session_needs_no_totp(lab):
    lab['mode'] = 'session'
    assert lab['run']()[0] == 0
    assert lab['posts'] == [] and lab['otp_calls'] == 0


def test_actual_yaml_direct_totp_resumes_native_phase(lab):
    lab['mode'] = 'direct_otp'
    assert lab['run']()[0] == 0
    assert lab['posts'] == ['/otp-submit'] and lab['otp_calls'] == 1


def test_native_default_and_recovery_share_task_history(lab):
    lab['mode'] = 'session'
    result, rows, _ = lab['run'](None)
    assert result == 0 and len(rows) == 8
    assert [m[:2] for m in lab['months']] == [(2026, 1), (2025, 12), (2025, 11), (2025, 10)]
    lab['months'].clear()
    result, rows, _ = lab['run'](date(2025, 1, 15))
    assert result == 0 and len(rows) == 34
    assert len(lab['months']) == 13 and lab['months'][-1][:2] == (2025, 1)
    assert len({row['task_id'] for row in rows}) == 1
    assert sum(row['duplicate_of_id'] is not None for row in rows) == 8


def test_actual_yaml_selects_offered_pea_pme(lab):
    lab['mode'] = 'session'
    result, rows, _ = lab['run'](account_type='PEA-PME')
    assert result == 0 and len(rows) == 2
    assert all('nc=43' in url for url, _ in lab['pdfs'])


def test_actual_yaml_password_to_final_skips_totp(lab):
    lab['mode'] = 'password'
    result, rows, runs = lab['run']()
    assert result == 0 and len(rows) == 2
    assert runs[-1]['result'] == 'success'
    assert lab['final_sessions'] == 2  # Login response, then calendar entry.
    assert lab['posts'] == ['/password'] and lab['otp_calls'] == 0
    assert all(lab['reservations'])


def test_actual_yaml_password_to_totp_without_chooser(lab):
    lab['mode'] = 'without_chooser'
    result, rows, _ = lab['run']()
    assert result == 0 and len(rows) == 2
    assert lab['posts'] == ['/password', '/otp-submit']
    assert lab['otp_calls'] == 1 and all(lab['reservations'])


def test_otp_submission_without_final_session_is_not_replayed(lab, monkeypatch):
    outcomes = iter(("resume", "cancel"))
    monkeypatch.setattr(runner, "pause_loop", lambda *_a, **_k: next(outcomes))
    lab['fault'] = 'finalization'
    result, rows, _ = lab['run']()
    assert result == 1 and not rows
    assert lab['posts'] == ['/password', '/otp-submit']
    assert lab['otp_calls'] == 1


def test_actual_yaml_blocks_after_one_unproven_login_until_cleared(lab):
    lab["fault"] = "finalization"
    assert lab["run"]()[0] == 1
    assert lab["posts"] == ["/password", "/otp-submit"]

    assert lab["run"]()[0] == 1
    assert lab["posts"] == ["/password", "/otp-submit"]
    assert lab["otp_calls"] == 1 and not lab["pdfs"]

    db = Database(lab["db_path"])
    try:
        task_id = db.conn.execute("SELECT id FROM Task").fetchone()[0]
        task = db.get_task(task_id)
        assert task["login_locked"] and task["login_failures"] == 1
        assert db.clear_login_lock(task_id)
    finally:
        db.close()

    lab["fault"] = None
    assert lab["run"]()[0] == 0
    assert lab["posts"] == ["/password", "/otp-submit"] * 2


def test_actual_yaml_months_cross_year_include_first_partial_month(lab):
    lab['mode'] = 'session'
    result, rows, _ = lab['run'](date(2025, 12, 20))
    assert result == 0 and len(rows) == 4
    assert [m[:2] for m in lab['months']] == [(2026, 1), (2025, 12)]


@pytest.mark.parametrize('fault', ['missing_empty', 'pdf_account', 'pdf_missing', 'account'])
def test_source_failure_has_no_original_read(lab, fault):
    lab.update(mode='session', fault=fault)
    assert lab['run'](timeout_ms=1500)[0] == 1
    assert not lab['pdfs']


def test_explicit_empty_keeps_engine_failure_semantics(lab):
    lab.update(mode='session', empty=True)
    result, rows, runs = lab['run']()
    assert result == 1 and not rows
    assert runs[-1]['result'] == 'failure'


@pytest.mark.parametrize('options', [{'max_months': 1}, {'max_items': 1}, {'timeout_ms': 1}])
def test_each_traversal_bound(lab, options):
    lab['mode'] = 'session'
    assert lab['run'](date(2025, 12, 20), **options)[0] == 1
    assert not lab['pdfs']


def test_actual_candidate_all_c3_gates(lab, tmp_path, monkeypatch):
    text = lab['path'].read_text()
    assert recipes.validate_recipe(text)[0]
    saved = tmp_path / 'save.yaml'
    assert recipes.save_recipe(saved, text)[0]
    assert recipes.load_recipe(saved)[0]
    assert lab['run']()[0] == 0
    source = config.RECIPE_DIR / 'bourse_direct_adapter.py'
    before = source.read_bytes()
    try:
        source.write_text('CHAINS = {"bad": [{"method": "unknown"}]}\ndef collect(api, options): pass\n')
        assert not recipes.validate_recipe(text)[0]
        assert not recipes.save_recipe(saved, text)[0]
        assert saved.read_text() == text
        assert not recipes.load_recipe(saved)[0]
        monkeypatch.setattr(runner.display, 'allocate_display', lambda *_a: pytest.fail('display acquired after invalid C3'))
        monkeypatch.setattr(runner, '_vault_preflight', lambda *_a: pytest.fail('vault acquired after invalid C3'))
        monkeypatch.setattr(runner, '_launch_browser', lambda *_a: pytest.fail('browser acquired after invalid C3'))
        assert lab['run']()[0] == 1
    finally:
        source.write_bytes(before)
