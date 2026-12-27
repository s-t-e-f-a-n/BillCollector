# -*- coding: utf-8 -*-
"""R1 safety contract: the closed method surface, control words, and the
document allowlist (plan 1797110880497, step S1).

Repo-wide positive (every local recipe passes the full gate), the
negative matrix (non-allowlisted method, press key, control words, scope
check), the surface drift detector, the schema<->constant equality, and
the document-extension decision.
"""

import yaml
from types import SimpleNamespace

from billcollector import config, recipe_safety, recipes, runner
from billcollector.recipes import validate_recipe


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
def test_every_local_recipe_passes_the_full_gate():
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
