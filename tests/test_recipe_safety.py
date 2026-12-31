# -*- coding: utf-8 -*-
"""R1 safety contract: the closed method surface, control words, and the
document allowlist (plan 1797110880497, step S1).

Repo-wide positive (every local recipe passes the full gate), the
negative matrix (non-allowlisted method, press key, control words, scope
check), the surface drift detector, the schema<->constant equality, and
the document-extension decision.
"""

import pytest
import yaml
from types import SimpleNamespace

from billcollector import config, recipe_safety, recipes, runner
from billcollector.recipes import validate_recipe

pytestmark = pytest.mark.default_portal_policy


def document(methods, **step_options):
    return {'services': [{'serviceName': 'synthetic', 'steps': [
        {'step': 1, 'methods': [{'method': 'goto',
                                  'arguments': [{'url': 'https://synthetic.example'}]}]},
        {'step': 17, 'methods': methods, **step_options}]}]}


def local_recipe_files():
    return sorted(config.RECIPE_DIR.glob("recipe-pw__*.yaml"))


def load_local_recipe(name):
    path = config.RECIPE_DIR / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# (a) Repo-wide positive: every local recipe (test fixtures + bourse
# direct) passes the full validate_recipe gate, safety contract included.
def test_every_local_recipe_passes_the_full_gate(local_portal_policy):
    files = local_recipe_files()
    assert len(files) >= 9, "expected the shipped local recipes on disk"
    for path in files:
        ok, error, data = validate_recipe(path.read_text(encoding="utf-8"))
        assert ok, f"{path.name}: {error}"
        assert data is not None


# (b) Negatives.
def test_evaluate_is_rejected_by_the_full_gate():
    # The schema's closed enum refuses it first (defense layer 1); the
    # structured location still names the method.
    recipe = document([{'method': 'evaluate',
                        'arguments': [{'expression': '() => 1'}]}])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert 'evaluate' in error


def test_method_surface_gate_rejects_non_allowlisted_methods_directly():
    # Defense layer 2: the Python gate rejects independently of the
    # schema (a recipe that bypasses it between gate and dispatch is
    # refused here; the runner dispatch check, S2, is layer 3).
    for method in ('evaluate', 'route', 'hover', 'fly_to_moon'):
        recipe = document([{'method': method}])
        try:
            recipe_safety.validate_safety_method_surface(recipe)
        except ValueError as error:
            assert method in str(error)
            assert 'synthetic' in str(error)
            assert '17' in str(error)
        else:
            raise AssertionError(f'{method} was not rejected')


def test_reserved_methods_pass_the_method_surface_gate():
    recipe = document([
        {'method': 'wait_user',
         'arguments': [{'prompt': 'Continue',
                        'until': {'role': 'main'}}]},
    ])
    recipe_safety.validate_safety_method_surface(recipe)
    assert {'wait_user'} <= recipe_safety.recipe_method_names(recipe)


def test_press_key_outside_the_allowed_set_is_rejected():
    recipe = document([
        {'method': 'get_by_role', 'arguments': [{'role': 'textbox'}]},
        {'method': 'press', 'arguments': [{'key': 'Backspace'}]},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)
    assert 'press' in error


def test_press_allowed_keys_and_positional_form_pass():
    for entry in ({'method': 'press', 'arguments': [{'key': 'Enter'}]},
                  {'method': 'press', 'arguments': [{'key': 'Tab'}]},
                  {'method': 'press', 'arguments': ['Enter']}):
        recipe = document([
            {'method': 'get_by_role', 'arguments': [{'role': 'textbox'}]},
            entry,
        ])
        ok, error, _data = validate_recipe(yaml.safe_dump(recipe))
        assert ok, f"{entry}: {error}"


def test_locator_targeting_a_blocklist_word_is_rejected():
    recipe = document([
        {'method': 'get_by_text', 'arguments': [{'text': 'Zahlen'}]},
        {'method': 'click'},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)
    assert 'get_by_text' in error
    assert "'zahlen'" in error
    assert 'Zahlen' not in error  # the argument value stays out


def test_selector_containing_a_blocklist_word_is_rejected():
    recipe = document([
        {'method': 'locator',
         'arguments': [{'selector': 'a[data-action="pay"]'}]},
        {'method': 'click'},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)
    assert "'pay'" in error
    assert 'a[data-action="pay"]' not in error  # the value stays out


def _bind_document(options, download_key_attribute='data-bc-invoice-key'):
    """A bind step followed by the matching download_all collection step
    (so the method contract's dangling-bind rule cannot shadow the safety
    contract layer under test)."""
    steps = [
        {'step': 1, 'methods': [{'method': 'goto',
                                  'arguments': [{'url': 'https://synthetic.example'}]}]},
        {'step': 17, 'methods': [{'method': 'bind_invoice_keys',
                                  'arguments': [options]}]},
        {'step': 18, 'methods': [
            {'method': 'locator', 'arguments': [{'selector': 'a.invoice'}]},
            {'method': 'download_all', 'arguments': [{
                'key_attribute': download_key_attribute, 'max_items': 2,
                'timeout_ms': 5000, 'event_window_ms': 20}]}]},
    ]
    return {'services': [{'serviceName': 'synthetic', 'steps': steps}]}


def test_bind_invoice_keys_passes_the_method_surface_gate():
    # The bind is reserved (methods._RESERVED): the closed surface passes
    # it through to its own contract - no change to this gate.
    recipe = document([{'method': 'bind_invoice_keys',
                        'arguments': [{'locator': {'selector': 'a.invoice'},
                                       'key_from': {'row_cell': 1}}]}])
    recipe_safety.validate_safety_method_surface(recipe)
    assert 'bind_invoice_keys' in recipe_safety.recipe_method_names(recipe)


def test_bind_locator_selector_with_a_blocklist_word_is_rejected():
    # The C3a security posture: the bind's locator.selector is a targeting
    # string nested in the argument object and is scanned like any other
    # locator target.
    recipe = _bind_document({'locator': {'selector': 'a[title="Zahlen jetzt"]'},
                             'key_from': {'row_cell': 1}})
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)
    assert 'bind_invoice_keys' in error
    assert 'locator.selector' in error
    assert "'zahlen'" in error
    assert 'Zahlen jetzt' not in error  # the argument value stays out


def test_bind_locator_selector_is_scanned_directly_by_the_control_word_gate():
    recipe = _bind_document({'locator': {'selector': 'a.pay-now'},
                             'key_from': {'row_cell': 1}})
    try:
        recipe_safety.validate_control_words(recipe)
    except ValueError as error:
        text = str(error)
        assert 'bind_invoice_keys' in text
        assert 'locator.selector' in text
        assert "'pay'" in text
        assert 'a.pay-now' not in text  # the argument value stays out
    else:
        raise AssertionError('a bind locator with a control word was not refused')


def test_bind_locator_selector_without_a_blocklist_word_passes():
    recipe = _bind_document({'locator': {'selector': 'a[title="Télécharger"]'},
                             'key_from': {'cell_selector': '.period'},
                             'key_format': 'month_year'})
    recipe_safety.validate_control_words(recipe)
    recipe_safety.validate_safety_method_surface(recipe)


def test_fill_value_with_a_blocklist_word_is_not_rejected():
    # Scope check: fill/press values are data, not click targets.
    recipe = document([
        {'method': 'get_by_role', 'arguments': [{'role': 'textbox'}]},
        {'method': 'fill', 'arguments': [{'value': 'Zahlen jetzt'}]},
    ])
    ok, error, _data = validate_recipe(yaml.safe_dump(recipe))
    assert ok, error


def test_document_noun_locator_passes_the_control_word_gate():
    # Whole-word matching: the noun passes, the imperative is caught.
    ok, error, _data = validate_recipe(yaml.safe_dump(document([
        {'method': 'get_by_text', 'arguments': [{'text': 'Zahlung'}]},
        {'method': 'click'},
    ])))
    assert ok, error


def test_safety_contract_holds_on_the_doctor_path():
    # check_methods=False (the doctor's method-chain skip): the safety
    # contract is independent of method-chain validity and still applies.
    recipe = document([
        {'method': 'get_by_role', 'arguments': [{'role': 'textbox'}]},
        {'method': 'press', 'arguments': [{'key': 'Delete'}]},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe),
                                      check_methods=False)
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)


# (c) Surface audit / drift detector: the non-reserved methods actually
# used across the local recipes stay inside the allowlist.
def test_local_recipe_method_usage_stays_within_the_allowlist():
    used = set()
    for path in local_recipe_files():
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        used |= recipe_safety.recipe_method_names(data)
    non_reserved = used - recipe_safety.RESERVED_METHODS
    assert non_reserved, 'expected the local recipes to use methods'
    assert non_reserved <= set(recipe_safety.SAFETY_METHOD_ALLOWLIST), \
        f'methods outside the allowlist: {sorted(non_reserved - set(recipe_safety.SAFETY_METHOD_ALLOWLIST))}'
    assert 'evaluate' not in used


# (d) Schema<->constant equality: the schema's closed playwrightMethod
# enum equals the safety constant (no drift between the two sources).
def test_schema_playwright_method_enum_matches_the_safety_constants():
    with open(config.RECIPE_SCHEMA, encoding='utf-8') as handle:
        schema = yaml.safe_load(handle)
    enum = schema['definitions']['playwrightMethod']['properties']['method']
    assert set(enum['enum']) == set(recipe_safety.PLAYWRIGHT_METHOD_SURFACE)
    # And the allowlist part of the enum is the non-reserved allowlist
    # itself.
    assert set(enum['enum']) - set(recipe_safety.PLAYWRIGHT_RESERVED) \
        == set(recipe_safety.SAFETY_METHOD_ALLOWLIST)


# The document allowlist decision (deny-by-default on the extension of
# the suggested filename).
def test_document_extension_allows_the_allowlisted_set():
    for filename, ext in (('invoice.pdf', 'pdf'), ('invoices.csv', 'csv'),
                          ('export.XLSX', 'xlsx'), ('bundle.zip', 'zip'),
                          ('archive.ZIP', 'zip')):
        assert recipe_safety.check_document_extension(filename) == ext


def test_document_extension_refuses_unknown_and_missing_extensions():
    for filename in ('photo.jpg', 'script.exe', 'archive.tar', 'noext',
                     'weird.pdf.bak'):
        try:
            recipe_safety.check_document_extension(filename)
        except ValueError as error:
            assert str(error).startswith('download refused: extension ')
            assert 'not in the document allowlist' in str(error)
        else:
            raise AssertionError(f'{filename} was not refused')


# (e) R1 layer 3: the runner dispatch refuses a method that bypassed the
# validation gate, and lets the reserved methods pass to their own contracts.
class _DispatchPage:
    """A page whose interactive-element scan returns nothing (a fast PageState)."""

    def evaluate(self, script):
        return True if "MutationObserver" in script else []


def test_dispatch_refuses_a_non_allowlisted_method_that_bypassed_the_gate():
    # The gate (layer 2) was bypassed: _process_step is driven directly with a
    # method outside the allowlist. The dispatch check (layer 3) refuses it
    # before any Playwright attribute is resolved, under the non-graceful
    # abort semantics.
    page = _DispatchPage()
    bcs = SimpleNamespace(page=page, service='synthetic')
    step = {'step': 1, 'methods': [
        {'method': 'evaluate', 'arguments': [{'expression': '() => 1'}]}]}
    try:
        runner._process_step(bcs, step)
    except runner.StepAbortError as error:
        assert 'evaluate' in str(error)
        assert 'refused at dispatch' in str(error)
    else:
        raise AssertionError('a non-allowlisted method was not refused at dispatch')


def test_dispatch_refusal_is_recorded_and_the_run_continues_when_graceful():
    page = _DispatchPage()
    bcs = SimpleNamespace(page=page, service='synthetic')
    step = {'step': 1, 'methods': [{'method': 'hover'}], 'graceful': True}
    state = runner._process_step(bcs, step)
    errors = state.error_status.get('error', [])
    assert any('refused at dispatch' in str(entry) for entry in errors)
    assert any(entry.get('method') == 'hover' for entry in errors)


def test_reserved_methods_pass_the_dispatch_check_to_their_own_contracts():
    # A reserved method that reaches the standard dispatch is not refused by
    # the safety check: it is dispatched to the page, whose own contract owns
    # it. A page that provides it succeeds with no safety refusal.
    page = _DispatchPage()
    page.wait_user = lambda **_kwargs: None
    bcs = SimpleNamespace(page=page, service='synthetic')
    step = {'step': 1, 'methods': [
        {'method': 'wait_user', 'arguments': [{'prompt': 'continue'}]}]}
    state = runner._process_step(bcs, step)
    assert not state.error_status


def test_get_by_id_is_in_safety_constants():
    assert 'get_by_id' in recipe_safety.SAFETY_METHOD_ALLOWLIST
    assert 'get_by_id' in recipe_safety.LOCATOR_METHODS
    assert 'id' in recipe_safety.LOCATOR_TARGET_KEYS


def test_get_by_id_step_passes_validate_recipe():
    recipe = document([
        {'method': 'get_by_id', 'arguments': [{'id': 'download-invoice'}]},
        {'method': 'click'},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert ok, error
    assert data is not None


def test_get_by_id_control_word_is_rejected():
    recipe = document([
        {'method': 'get_by_id', 'arguments': [{'id': 'zahlen-now'}]},
        {'method': 'click'},
    ])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.SAFETY_CONTRACT_ERROR)
    assert 'get_by_id' in error
    assert "'zahlen'" in error
    assert 'zahlen-now' not in error


def test_password_in_goto_url_is_rejected():
    recipe = document([])
    recipe['services'][0]['steps'][0]['methods'][0]['arguments'][0]['url'] = \
        'https://synthetic.example/{{PASSWORD}}'
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith('invalid variable contract: ')
    assert 'credential variable' in error


@pytest.mark.parametrize(('method', 'arguments'), [
    ('fill', [{'value': 'prefix-{{PASSWORD}}'}]),
    ('fill', [{'selector': '{{USERNAME}}'}]),
    ('fill', [{'{{PASSWORD}}': 'value'}]),
    ('press', [{'key': '{{PASSWORD}}'}]),
    ('click', [{'value': '{{PASSWORD}}'}]),
    ('wait_user', [{'prompt': '{{OTP}}'}]),
])
def test_credential_tokens_are_rejected_outside_their_exact_sinks(method, arguments):
    ok, error, data = validate_recipe(yaml.safe_dump(document([
        {'method': method, 'arguments': arguments}])))
    assert not ok
    assert data is None
    assert 'credential variable' in error


def test_nested_fill_value_is_not_an_exact_credential_sink():
    from billcollector.variables import validate_credential_arguments

    with pytest.raises(ValueError, match='credential variable'):
        validate_credential_arguments(
            'fill', [{'options': {'value': '{{PASSWORD}}'}}])


@pytest.mark.parametrize('arguments', [
    [{'key': '{{OTP}}'}],
    ['{{OTP}}'],
])
def test_otp_is_allowed_as_an_exact_press_key(arguments):
    ok, error, data = validate_recipe(yaml.safe_dump(document([
        {'method': 'locator', 'arguments': [{'selector': '#otp'}]},
        {'method': 'press', 'arguments': arguments},
    ])))
    assert ok, error
    assert data is not None


@pytest.mark.parametrize('url', [
    'http://example.com/',
    'https://127.0.0.1/',
    'https://127.1/',
    'https://2130706433/',
    'https://0x7f000001/',
    'https://localhost/',
    'https://10.0.0.1/',
    'https://172.16.0.1/',
    'https://192.168.1.1/',
    'https://169.254.169.254/',
    'https://[::1]/',
    'https://[fe80::1]/',
    'https://host.docker.internal/',
    'file:///etc/passwd',
    'javascript:alert(1)',
    'https://user:secret@example.com/',
])
def test_goto_policy_refuses_insecure_and_local_destinations(url, monkeypatch):
    monkeypatch.delenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, raising=False)
    recipe = document([])
    recipe['services'][0]['steps'][0]['methods'][0]['arguments'][0]['url'] = url
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert error.startswith(recipes.GOTO_POLICY_ERROR)
    assert 'secret' not in error


def test_http_opt_in_never_allows_private_destinations(monkeypatch):
    recipe = document([])
    goto = recipe['services'][0]['steps'][0]['methods'][0]['arguments'][0]
    monkeypatch.delenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, raising=False)
    goto['url'] = 'http://example.com/'
    assert not validate_recipe(yaml.safe_dump(recipe))[0]
    monkeypatch.setenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, '1')
    assert validate_recipe(yaml.safe_dump(recipe))[0]
    goto['url'] = 'http://127.0.0.1:8787/'
    assert not validate_recipe(yaml.safe_dump(recipe))[0]
    goto['url'] = 'https://127.0.0.1:8787/'
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


def test_local_portal_policy_is_explicit_test_scope(local_portal_policy):
    recipe = document([])
    recipe['services'][0]['steps'][0]['methods'][0]['arguments'][0]['url'] = \
        'http://127.0.0.1:8787/'
    assert validate_recipe(yaml.safe_dump(recipe))[0]


class _OriginPage:
    def __init__(self, url):
        self.url = url
        self.received = []

    def evaluate(self, _script):
        return []

    def fill(self, value):
        self.received.append(value)

    def goto(self, url):
        self.received.append(url)

    def press(self, key):
        self.received.append(key)


def _fill_step(value='{{PASSWORD}}'):
    return {'step': 1, 'methods': [
        {'method': 'fill', 'arguments': [{'value': value}]}]}


def test_runtime_rejects_invalid_credential_placement_before_fill():
    page = _OriginPage('https://synthetic.example/')
    bcs = SimpleNamespace(service='synthetic', page=page, pwd='secret')
    with pytest.raises(runner.StepAbortError):
        runner._process_step(bcs, _fill_step('prefix-{{PASSWORD}}'))
    assert page.received == []


def test_reserved_dispatch_rejects_credentials_before_pause_or_login_setup():
    wait_method = {'method': 'wait_user', 'arguments': [
        {'until': {'selector': '{{PASSWORD}}'}}]}
    with pytest.raises(ValueError, match='credential variable'):
        runner._execute_wait_user_step(SimpleNamespace(), {'step': 1}, wait_method)
    login = {'methods': [{'method': 'login', 'arguments': [
        {'success': {'selector': '{{PASSWORD}}'}}]}]}
    ctx = SimpleNamespace(bcs=SimpleNamespace(service='synthetic'))
    with pytest.raises(ValueError, match='credential variable'):
        runner._execute_login(ctx, login)


def test_runtime_goto_policy_is_enforced_before_navigation(monkeypatch):
    monkeypatch.delenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, raising=False)
    page = _OriginPage('about:blank')
    bcs = SimpleNamespace(service='synthetic', page=page)
    step = {'step': 1, 'methods': [
        {'method': 'goto', 'arguments': [{'url': 'http://example.com/'}]}]}
    with pytest.raises(runner.StepAbortError):
        runner._process_step(bcs, step)
    assert page.received == []


def test_page_level_otp_press_is_refused_but_matching_locator_press_succeeds(monkeypatch):
    class Target:
        def __init__(self, url):
            self.url = url
            self.received = []

        def press(self, key):
            self.received.append(key)

    class Page(_OriginPage):
        def __init__(self, target):
            super().__init__('https://portal.invalid/login')
            self.target = target

        def locator(self, selector):
            return self.target

    target = Target('https://portal.invalid/login')
    page = Page(target)
    bcs = SimpleNamespace(
        service='synthetic', page=page, credential_uris=('https://portal.invalid/',))
    press = {'method': 'press', 'arguments': [{'key': '{{OTP}}'}]}
    with pytest.raises(runner.StepAbortError):
        runner._process_step(bcs, {'step': 1, 'methods': [press]})
    assert page.received == []
    monkeypatch.setitem(runner.VARIABLE_MAP, '{{OTP}}', lambda _bcs: '123456')
    state = runner._process_step(bcs, {'step': 1, 'methods': [
        {'method': 'locator', 'arguments': [{'selector': '#otp'}]}, press]})
    assert target.received == ['123456']
    assert not state.error_status


def test_matching_origin_allows_credential_fill():
    page = _OriginPage('https://portal.invalid/login')
    bcs = SimpleNamespace(
        service='synthetic', page=page, pwd='secret',
        credential_uris=('https://portal.invalid/',))
    state = runner._process_step(bcs, _fill_step())
    assert page.received == ['secret']
    assert not state.error_status


@pytest.mark.parametrize('uris', [(), None, ('https://portal.invalid/',)])
def test_non_matching_or_missing_origin_fails_closed_before_fill(uris):
    page = _OriginPage('https://attacker.invalid/login')
    bcs = SimpleNamespace(
        service='synthetic', page=page, pwd='secret', credential_uris=uris)
    with pytest.raises(runner.StepAbortError):
        runner._process_step(bcs, _fill_step())
    assert page.received == []


def test_target_frame_origin_not_top_page_origin_controls_fill():
    class Target:
        def __init__(self):
            self.received = []

        def evaluate(self, script):
            if 'ownerDocument' in script:
                return 'https://attacker.invalid/frame'
            return []

        def fill(self, value):
            self.received.append(value)

    class Page(_OriginPage):
        def __init__(self, target):
            super().__init__('https://portal.invalid/')
            self.target = target

        def locator(self, selector):
            return self.target

    target = Target()
    page = Page(target)
    bcs = SimpleNamespace(
        service='synthetic', page=page, pwd='secret',
        credential_uris=('https://portal.invalid/',))
    step = {'step': 1, 'methods': [
        {'method': 'locator', 'arguments': [{'selector': '#password'}]},
        {'method': 'fill', 'arguments': [{'value': '{{PASSWORD}}'}]},
    ]}
    with pytest.raises(runner.StepAbortError):
        runner._process_step(bcs, step)
    assert target.received == []


@pytest.mark.parametrize(('target', 'uris'), [
    ('https://portal.example.com/login', ['https://portal.example.com/other']),
    ('https://portal.example.com:443/login', ['https://portal.example.com']),
    ('https://accounts.example.co.uk/login', ['https://example.co.uk']),
    ('http://127.0.0.1:8787/login', ['http://127.0.0.1:8787']),
    ('http://127.1:8787/login', ['http://127.0.0.1:8787']),
])
def test_credential_origin_matching_accepts_exact_host_and_etld_plus_one(target, uris):
    recipe_safety.ensure_credential_origin(target, uris)


@pytest.mark.parametrize(('target', 'uris'), [
    ('http://accounts.example.co.uk/', ['https://example.co.uk']),
    ('https://accounts.example.co.uk:444/', ['https://example.co.uk']),
    ('https://example.co.uk.attacker.test/', ['https://example.co.uk']),
    ('https://portal.example.com/', []),
    ('https://portal.example.com/', None),
    ('https://portal.example.com/', ['not-a-url']),
])
def test_credential_origin_matching_fails_closed(target, uris):
    with pytest.raises(ValueError, match='credential input refused'):
        recipe_safety.ensure_credential_origin(target, uris)


def test_legacy_dispatch_also_fails_closed_on_origin_mismatch():
    import BillCollectorServices_pw as batch

    page = _OriginPage('https://attacker.invalid/login')
    bcs = SimpleNamespace(
        service='synthetic', page=page, pwd='secret',
        credential_uris=('https://portal.invalid/',))
    with pytest.raises(batch.StepAbortError):
        batch.process_step(bcs, _fill_step())
    assert page.received == []


def _local_legacy_recipe(tmp_path):
    recipe = document([])
    recipe['services'][0]['steps'][0]['methods'][0]['arguments'][0]['url'] = \
        'http://127.0.0.1:8787/'
    path = tmp_path / 'recipe.yaml'
    path.write_text(yaml.safe_dump(recipe), encoding='utf-8')
    return path


def test_legacy_recipe_validation_uses_default_goto_policy(tmp_path, monkeypatch):
    from helpers.BillCollectorCheckRecipe import CheckRecipe

    monkeypatch.delenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, raising=False)
    path = _local_legacy_recipe(tmp_path)
    assert CheckRecipe(str(path), str(config.RECIPE_SCHEMA)) is None


def test_legacy_recipe_validation_accepts_test_scoped_local_policy(
        tmp_path, local_portal_policy):
    from helpers.BillCollectorCheckRecipe import CheckRecipe

    path = _local_legacy_recipe(tmp_path)
    assert CheckRecipe(str(path), str(config.RECIPE_SCHEMA)) is not None


def test_real_browser_cross_origin_frame_fill_fails_closed(caplog):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from playwright.sync_api import sync_playwright

    def start_server(body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = body.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    frame_server, frame_thread = start_server(
        '<label for="password">Password</label><input id="password" type="password">')
    frame_origin = f'http://127.0.0.1:{frame_server.server_port}'
    page_server, page_thread = start_server(
        f'<iframe src="{frame_origin}/frame"></iframe>')
    page_origin = f'http://127.0.0.1:{page_server.server_port}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(page_origin)
            bcs = SimpleNamespace(
                service='synthetic', page=page, pwd='secret',
                credential_uris=(page_origin,))
            step = {'step': 1, 'methods': [
                {'method': 'frame_locator', 'arguments': [{'selector': 'iframe'}]},
                {'method': 'get_by_label', 'arguments': [{'text': 'Password'}]},
                {'method': 'fill', 'arguments': [{'value': '{{PASSWORD}}'}]},
            ]}
            with pytest.raises(runner.StepAbortError):
                runner._process_step(bcs, step)
            field = page.frame_locator('iframe').locator('#password')
            assert field.input_value() == ''
            bcs.credential_uris = (frame_origin,)
            state = runner._process_step(bcs, step)
            assert field.input_value() == 'secret'
            assert not state.error_status
            assert 'secret' not in caplog.text
            browser.close()
    finally:
        page_server.shutdown()
        frame_server.shutdown()
        page_server.server_close()
        frame_server.server_close()
        page_thread.join()
        frame_thread.join()


def _document_safety_options():
    return {
        'documents': {
            'container': 'table.invoices tbody tr',
            'fields': {
                'date': {'selector': 'td.date', 'format': '%d/%m/%Y'},
                'id': 'td.invoice-number',
                'link': 'a.invoice-download',
            },
        },
        'intent': {'strategy': 'all_unseen', 'sort_by': 'date'},
    }


def _document_safety_recipe(options):
    return document([{
        'method': 'download_documents',
        'arguments': [options],
    }])


def test_download_documents_is_reserved_and_safe_selectors_pass():
    recipe = _document_safety_recipe(_document_safety_options())
    recipe_safety.validate_safety_method_surface(recipe)
    recipe_safety.validate_control_words(recipe)


@pytest.mark.parametrize('field', ['container', 'date', 'id', 'link'])
def test_download_documents_scans_every_selector_for_control_words(field):
    options = _document_safety_options()
    documents = options['documents']
    if field == 'container':
        documents['container'] = 'tr[data-action="pay"]'
    elif field == 'date':
        documents['fields']['date']['selector'] = 'td[data-action="pay"]'
    else:
        documents['fields'][field] = 'a[data-action="pay"]'
    with pytest.raises(ValueError) as caught:
        recipe_safety.validate_control_words(_document_safety_recipe(options))
    text = str(caught.value)
    assert 'download_documents' in text
    assert "'pay'" in text
    assert 'data-action' not in text
