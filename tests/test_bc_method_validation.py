"""C3 recipe validation through the shared UI and run-start gates."""

import pytest
import yaml

from billcollector.methods import validate_method_recipe
from billcollector.recipes import validate_recipe


def document(methods, **step_options):
    return {'services': [{'serviceName': 'synthetic', 'steps': [
        {'step': 1, 'methods': [{'method': 'goto',
                                  'arguments': [{'url': 'https://synthetic.example'}]}]},
        {'step': 17, 'methods': methods, **step_options}]}]}


def bind_options(**overrides):
    """A minimal bind_invoice_keys option object (the C3a parameter table)."""
    options = {'locator': {'selector': 'a.invoice'}, 'key_from': {'row_cell': 1}}
    options.update(overrides)
    return options


def bind_document(arguments, download_key_attribute=None):
    """A goto, a single-method bind step, and (when asked) the following
    locator + download_all collection step on the given key attribute."""
    steps = [
        {'step': 1, 'methods': [{'method': 'goto',
                                  'arguments': [{'url': 'https://synthetic.example'}]}]},
        {'step': 17, 'methods': [{'method': 'bind_invoice_keys',
                                  'arguments': arguments}]},
    ]
    if download_key_attribute is not None:
        steps.append({'step': 18, 'methods': [
            {'method': 'locator', 'arguments': [{'selector': 'a.invoice'}]},
            {'method': 'download_all', 'arguments': [{
                'key_attribute': download_key_attribute, 'max_items': 2,
                'timeout_ms': 5000, 'event_window_ms': 20}]}]})
    return {'services': [{'serviceName': 'synthetic', 'steps': steps}]}


def test_unknown_method_is_rejected_with_location_without_argument_values():
    recipe = document([{'method': 'unknown_method',
                        'arguments': [{'value': 'synthetic-secret'}]}])
    ok, error, data = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert data is None
    assert 'synthetic' in error
    assert '17' in error
    assert 'unknown_method' in error
    assert 'synthetic-secret' not in error


def test_chain_tracks_properties_frames_and_void_actions():
    recipe = document([
        {'method': 'get_by_role', 'arguments': [{'role': 'main'}]},
        {'method': 'first'},
        {'method': 'filter', 'arguments': [{'has_text': 'Invoice'}]},
        {'method': 'locator', 'arguments': [{'selector_or_locator': 'iframe'}]},
        {'method': 'content_frame'},
        {'method': 'get_by_label', 'arguments': [{'text': 'Account'}]},
        {'method': 'click'},
        {'method': 'fill', 'arguments': [{'value': '{{PASSWORD}}'}]},
    ])
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert ok, error


def test_method_on_wrong_chain_type_is_rejected():
    recipe = document([
        {'method': 'locator', 'arguments': [{'selector': 'button'}]},
        {'method': 'goto', 'arguments': [{'url': 'https://invalid.example'}]},
    ])
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'goto' in error
    assert '17' in error


@pytest.mark.parametrize('methods', [
    [{'method': 'goto', 'arguments': [{'url': 'private'}, {'unknown': 'secret'}]}],
    [{'method': 'goto', 'arguments': [{'url': 42}]}],
    [{'method': 'goto', 'arguments': [{'url': 'private'}, {'timeout': True}]}],
    [{'method': 'goto', 'arguments': [{'url': 'private'}, {'wait_until': 'secret'}]}],
    [{'method': 'locator', 'arguments': [{'selector': 'button'}]},
     {'method': 'first', 'arguments': [{'value': 'secret'}]}],
    [{'method': '_impl_obj'}],
])
def test_invalid_arguments_and_private_attributes_are_rejected(methods):
    ok, error, _ = validate_recipe(yaml.safe_dump(document(methods)))
    assert not ok
    assert 'synthetic' in error
    assert '17' in error
    assert 'private' not in error
    assert 'secret' not in error


@pytest.mark.parametrize('arguments', [
    [{'unexpected': 'secret'}], [{'prompt': 12}], [{'until': 'secret'}],
    [{'until': {}}], [{'until': {'nonsense': 'secret'}}],
    [{'until': {'role': 'button', 'unknown': 'secret'}}],
])
def test_wait_user_arguments_are_validated(arguments):
    ok, error, _ = validate_recipe(yaml.safe_dump(document([
        {'method': 'wait_user', 'arguments': arguments}])))
    assert not ok
    assert 'wait_user' in error
    assert 'synthetic' in error
    assert '17' in error
    assert 'secret' not in error


@pytest.mark.parametrize('arguments', [[], [{'prompt': 'act'}],
    [{'until': {'role': 'button', 'name': 'Continue', 'exact': True}}],
    [{'until': {'selector': '#account'}}],
])
def test_wait_user_valid_options_are_preserved(arguments):
    ok, error, _ = validate_recipe(yaml.safe_dump(document([
        {'method': 'wait_user', 'arguments': arguments}])))
    assert ok, error


def test_schema_error_does_not_disclose_argument_value():
    recipe = document([{'method': 'goto', 'arguments': [{'url': ['synthetic-secret']}]}])
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'synthetic-secret' not in error
    assert 'synthetic' in error
    assert '17' in error


def test_unknown_variable_has_service_step_method_context():
    ok, error, _ = validate_recipe(yaml.safe_dump(document([
        {'method': 'goto', 'arguments': [{'url': 'private-{{UNKNOWN}}'}]}])))
    assert not ok
    assert 'synthetic' in error
    assert '17' in error
    assert 'goto' in error
    assert 'private' not in error


def test_run_start_rejects_unknown_method_before_resources(tmp_path, monkeypatch, capsys):
    from unittest.mock import Mock

    from billcollector import config, runner
    from billcollector.db import Database

    path = tmp_path / 'recipe.yaml'
    path.write_text(yaml.safe_dump(document([{'method': 'unknown_method'}])))
    monkeypatch.setattr(config, 'DB_FILE', tmp_path / 'isolated.db')
    db = Database(config.DB_FILE)
    task = db.create_task('synthetic', 'test', recipe_file=str(path))
    db.close()
    resources = Mock(side_effect=AssertionError('must not acquire resources'))
    monkeypatch.setattr(runner.display, 'allocate_display', resources)
    monkeypatch.setattr(runner, '_vault_preflight', resources)
    monkeypatch.setattr(runner, 'sync_playwright', resources)
    assert runner.run_task(task) == 1
    resources.assert_not_called()
    error = capsys.readouterr().err
    assert 'synthetic' in error and '17' in error and 'unknown_method' in error


def test_shipped_recipes_and_documented_login_candidate_validate(local_portal_policy):
    import re
    import subprocess
    from pathlib import Path

    from tests.scenarios import SERVICE_TO_SITE

    root = Path(__file__).resolve().parents[1]
    tracked = subprocess.run(
        ['git', 'ls-files', '--', 'apps/recipes_playwright/recipe-pw__*.yaml'],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    paths = [root / name for name in tracked]
    # The engine ships only the test* mock-portal recipes (regression +
    # onboarding) - since the Community Recipe Library phase 1 slimming the
    # real-portal recipes live in the official billcollector-recipes
    # catalog - plus the D5 exception: the bourse_direct recipe ships with
    # its trusted adapter boundary and must version with it.
    test_paths = [p for p in paths if p.name.startswith('recipe-pw__test')]
    expected_fixtures = {f'recipe-pw__{service}.yaml' for service in SERVICE_TO_SITE}
    missing_fixtures = expected_fixtures - {path.name for path in test_paths}
    assert not missing_fixtures, sorted(missing_fixtures)
    assert {p.name for p in paths} - {p.name for p in test_paths} == {'recipe-pw__bourse_direct.yaml'}
    for path in paths:
        ok, error, _ = validate_recipe(path.read_text())
        assert ok, (path.name, error)
    text = (root / 'doc/SAFE_LOGIN.md').read_text()
    candidate = re.search(r'```yaml\n(.*?)```', text, re.S)[1]
    ok, error, _ = validate_recipe(candidate)
    assert ok, error


@pytest.mark.parametrize('place', ['download', 'preparation', 'submit', 'phase'])
def test_nested_method_errors_have_the_child_step_context(place):
    child = {'step': 42, 'methods': [
        {'method': 'locator', 'arguments': [{'selector': '#account'}]},
        {'method': 'fill', 'arguments': [{'unsupported': 'secret'}]},
    ]}
    if place == 'download':
        recipe = document([{'method': 'expect_download'}], steps=[child])
    else:
        submit = {'step': 43, 'methods': [
            {'method': 'locator', 'arguments': [{'selector': '#submit'}]},
            {'method': 'click'}]}
        success = {'selector': '#account'}
        options = {'steps': [child], 'submit': submit}
        if place == 'submit':
            child['methods'][-1]['method'] = 'click'
            options = {'submit': child}
        if place == 'phase':
            options = {'phases': [{'steps': [child], 'submit': submit, 'success': success}]}
        recipe = document([{'method': 'login', 'arguments': [{'success': success}]}], **options)
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'synthetic' in error and '42' in error
    assert 'secret' not in error


@pytest.mark.parametrize('methods', [
    [{'method': 'locator', 'arguments': [{'selector': 'iframe'}]},
     {'method': 'content_frame'},
     {'method': 'get_by_label', 'arguments': [{'text': 'Name'}]}, {'method': 'click'}],
    [{'method': 'frame_locator', 'arguments': [{'selector': 'iframe'}]},
     {'method': 'locator', 'arguments': [{'selector_or_locator': 'a'}]},
     {'method': 'click'}],
    [{'method': 'locator', 'arguments': [{'selector': '#row'}]},
     {'method': 'click', 'arguments': [
         {'position': {'x': 0, 'y': 0}}, {'force': True}]}],
])
def test_public_return_types_and_typed_options_remain_supported(methods):
    # Closed surface (R1): the allowlisted methods keep C3's argument
    # validation against the installed Playwright - public return types
    # continue the chain, typed options (incl. nested dicts) are checked.
    ok, error, _ = validate_recipe(yaml.safe_dump(document(methods)))
    assert ok, error


@pytest.mark.parametrize('key', ['role', 'test_id', 'placeholder', 'label', 'text', 'selector'])
def test_wait_user_recognized_locator_keys_remain_supported(key):
    value = 'button' if key == 'role' else 'Account'
    ok, error, _ = validate_recipe(yaml.safe_dump(document([
        {'method': 'wait_user', 'arguments': [{'until': {key: value}}]}])))
    assert ok, error


def test_required_playwright_arguments_are_checked():
    ok, error, _ = validate_recipe(yaml.safe_dump(document([{'method': 'goto'}])))
    assert not ok
    assert 'synthetic' in error and '17' in error and 'goto' in error


def test_login_positional_enter_submit_is_preserved():
    recipe = document([{'method': 'login', 'arguments': [{'success': {'selector': '#account'}}]}],
                      submit={'step': 42, 'methods': [
                          {'method': 'locator', 'arguments': [{'selector': '#submit'}]},
                          {'method': 'press', 'arguments': ['Enter']}]})
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert ok, error


def test_malformed_method_identifier_is_not_dumped_in_schema_errors():
    recipe = document([{'method': {'value': 'synthetic-secret'}}])
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'synthetic-secret' not in error


def test_until_label_and_placeholder_use_real_playwright_arguments():
    from playwright.sync_api import sync_playwright

    from billcollector.runner import _locator_for

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content('<label>Name<input placeholder="Account"></label>')
            assert _locator_for(page, {'label': 'Name'}).count() == 1
            assert _locator_for(page, {'placeholder': 'Account'}).count() == 1
        finally:
            browser.close()


@pytest.mark.parametrize('methods,options', [
    ([{'method': 'expect_download', 'arguments': [{'timeout': 5}]}], {}),
    ([{'method': 'login', 'arguments': [{'success': {'selector': '#account'}}]}],
     {'graceful': True}),
    ([{'method': 'locator', 'arguments': [{'selector': '#more'}]},
      {'method': 'click_until_absent', 'arguments': [
          {'progress_selector': '.row', 'max_clicks': 0, 'timeout_ms': 100}]}], {}),
])
def test_reserved_action_errors_are_safe_and_located(methods, options):
    ok, error, _ = validate_recipe(yaml.safe_dump(document(methods, **options)))
    assert not ok
    assert 'synthetic' in error and '17' in error


def test_invalid_recipe_is_not_written_and_cannot_start(tmp_path):
    from billcollector.recipes import save_recipe

    path = tmp_path / 'recipe.yaml'
    original = yaml.safe_dump(document([{'method': 'goto', 'arguments': [{'url': 'about:blank'}]}]))
    path.write_text(original)
    invalid = yaml.safe_dump(document([{'method': 'unknown_method'}]))
    ok, error = save_recipe(path, invalid)
    assert not ok and '17' in error
    assert path.read_text() == original


@pytest.mark.parametrize('result, continuation', [
    ('inner_text', 'first'), ('count', 'last'),
])
def test_non_playwright_results_cannot_continue_a_method_chain(result, continuation):
    methods = [
        {'method': 'locator', 'arguments': [{'selector': '#account'}]},
        {'method': result},
    ]
    ok, error, _ = validate_recipe(yaml.safe_dump(document(methods)))
    assert ok, error  # A primitive result can end a chain.
    methods.append({'method': continuation})
    ok, error, _ = validate_recipe(yaml.safe_dump(document(methods)))
    assert not ok
    assert continuation in error
    # The continuation is allowlisted (the closed surface admits it), so
    # the chain check is C3's: a str/int result has no such Playwright
    # attribute. (Non-allowlisted continuations are refused by the schema
    # enum before C3 - test_recipe_safety covers that layer.)
    assert 'unknown public Playwright attribute' in error


@pytest.mark.parametrize('constraint, expected, value', [
    ('required', ['step'], {'value': 'synthetic-secret'}),
    ('enum', ['allowed'], 'synthetic-secret'),
    ('const', 'expected', 'synthetic-secret'),
])
def test_schema_diagnostics_include_only_expected_schema_values(
        tmp_path, constraint, expected, value):
    schema_path = tmp_path / 'schema.yaml'
    schema_path.write_text(yaml.safe_dump({constraint: expected}))
    ok, error, _ = validate_recipe(yaml.safe_dump(value), schema_path)
    assert not ok
    assert str(expected) in error
    assert 'synthetic-secret' not in error


@pytest.fixture
def calendar_recipe():
    return document([
        {'method': 'locator', 'arguments': [{'selector': '#calendar'}]},
        {'method': 'replacement_calendar', 'arguments': [{
            'account_id': 'synthetic-account', 'account_selector': '.account',
            'year_selector': '.year', 'month_selector': '.month',
            'previous_selector': '.previous', 'item_selector': '.notice',
            'empty_selector': '.empty', 'ready_selector': '.ready', 'max_months': 3,
            'download_options': {'key_attribute': 'href', 'max_items': 8,
                                 'timeout_ms': 5000, 'event_window_ms': 100},
        }]},
    ])


def test_public_calendar_action_remains_valid_with_c3(calendar_recipe):
    ok, error, _ = validate_recipe(yaml.safe_dump(calendar_recipe))
    assert ok, error


@pytest.mark.parametrize('mutation', ['month_names', 'selector', 'event_window'])
def test_calendar_semantics_fail_with_secret_safe_coordinates(calendar_recipe, mutation):
    options = calendar_recipe['services'][0]['steps'][1]['methods'][1]['arguments'][0]
    if mutation == 'month_names':
        options['month_names'] = ['synthetic-secret'] * 12
    elif mutation == 'selector':
        options['ready_selector'] = ' '
    else:
        options['download_options']['event_window_ms'] = 5000
    ok, error, data = validate_recipe(yaml.safe_dump(calendar_recipe))
    assert not ok
    assert data is None
    assert 'synthetic' in error and '17' in error and 'replacement_calendar' in error
    assert 'synthetic-secret' not in error


def test_public_notice_identity_preserves_c3_method_validation():
    recipe = document([
        {'method': 'locator', 'arguments': [{'selector': 'a.notice'}]},
        {'method': 'download_all', 'arguments': [{
            'key_attribute': 'href', 'max_items': 2, 'timeout_ms': 5000,
            'event_window_ms': 20}]},
    ], notice_identity={'query_parameters': ['account', 'notice']})
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert ok, error
    recipe['services'][0]['steps'][1]['methods'][0]['method'] = 'unknown_method'
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'unknown_method' in error
    assert 'synthetic' in error and '17' in error


def test_public_notice_semantic_validation_is_kept_with_c3():
    recipe = document([{'method': 'goto', 'arguments': [{'url': 'https://synthetic.invalid'}]}],
                      notice_identity={'query_parameters': ['account']})
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert not ok
    assert 'notice identity contract' in error


def test_bind_invoice_keys_passes_the_full_gate_with_a_following_download_all():
    # The C3b1 scratch positive now clears the full gate: schema, method
    # contract (incl. the dangling-bind rule), safety, goto-first.
    for bind_attr, download_attr in (
            (None, 'data-bc-invoice-key'),
            ('data-bc-invoice-key', 'data-bc-invoice-key'),
            ('data-bc-key', 'data-bc-key')):
        options = bind_options()
        if bind_attr:
            options['key_attribute'] = bind_attr
        ok, error, data = validate_recipe(yaml.safe_dump(
            bind_document([options], download_key_attribute=download_attr)))
        assert ok, f"{bind_attr}/{download_attr}: {error}"
        assert data is not None


def test_download_all_allow_empty_passes_the_full_gate():
    for value, expected in ((True, True), (False, True), ('yes', False)):
        document = bind_document(
            [bind_options()], download_key_attribute='data-bc-invoice-key')
        entry = next(
            method for step in document['services'][0]['steps']
            for method in step['methods'] if method['method'] == 'download_all')
        entry['arguments'][0]['allow_empty'] = value
        ok, error, _ = validate_recipe(yaml.safe_dump(document))
        assert ok is expected, f'{value!r}: {error}'


def test_bind_invoice_keys_card_listing_passes_the_full_gate():
    ok, error, _ = validate_recipe(yaml.safe_dump(bind_document([bind_options(
        key_from={'cell_selector': '.name', 'row_selector': '.card'},
        allow_empty=True)], download_key_attribute='data-bc-invoice-key')))
    assert ok, error


def test_bind_invoice_keys_full_options_pass_the_method_gate():
    options = bind_options(
        key_format='month_year', key_attribute='data-bc-invoice-key',
        require_key=True, require_unique=False, rebind_on_change=True,
        expand={'selector': '.accordion', 'class_from': 'closed',
                'class_to': 'open'},
        incomplete_if={'selector': '.visually-hidden'})
    validate_method_recipe(bind_document(
        [options], download_key_attribute='data-bc-invoice-key'))


@pytest.mark.parametrize('arguments', [
    [],
    [42],
    [bind_options(), bind_options()],
    [bind_options(**{'locator': 'a.invoice'})],
    [bind_options(**{'locator': {}})],
    [bind_options(**{'locator': {'selector': '   '}})],
    [bind_options(**{'locator': {'selector': 'a.invoice', 'extra': 1}})],
    [bind_options(**{'key_from': {}})],
    [bind_options(**{'key_from': {'row_cell': 1, 'cell_selector': '.cell'}})],
    [bind_options(**{'key_from': {'row_cell': True}})],
    [bind_options(**{'key_from': {'row_cell': -1}})],
    [bind_options(**{'key_from': {'row_cell': 1.5}})],
    [bind_options(**{'key_from': {'cell_selector': ' '}})],
    [bind_options(**{'key_from': {'row_cell': 1, 'row_selector': '.card'}})],
    [bind_options(**{'key_from': {'cell_selector': '.cell', 'row_selector': ' '}})],
    [bind_options(**{'allow_empty': 'yes'})],
    [bind_options(**{'key_format': 'quarter'})],
    [bind_options(**{'key_attribute': '  '})],
    [bind_options(**{'require_key': 'yes'})],
    [bind_options(**{'require_unique': 0})],
    [bind_options(**{'rebind_on_change': 'no'})],
    [bind_options(**{'expand': {'selector': '.accordion'}})],
    [bind_options(**{'expand': {'selector': '.accordion', 'class_from': 'closed',
                                'class_to': 'open', 'extra': 1}})],
    [bind_options(**{'expand': {'selector': '.accordion', 'class_from': 'closed',
                                'class_to': ' '}})],
    [bind_options(**{'incomplete_if': {}})],
    [bind_options(**{'incomplete_if': {'selector': '.hidden', 'extra': 1}})],
    [bind_options(**{'unknown_parameter': 1})],
])
def test_bind_invoice_keys_argument_matrix_is_rejected(arguments):
    try:
        validate_method_recipe(bind_document(arguments))
    except ValueError as error:
        text = str(error)
        assert 'bind_invoice_keys' in text
        assert 'synthetic' in text
        assert '17' in text
    else:
        raise AssertionError(f'{arguments} was not rejected')


def test_bind_invoice_keys_diagnostics_do_not_contain_option_values():
    arguments = [{'locator': {'selector': 'synthetic-secret'},
                  'key_from': {'cell_selector': 'synthetic-secret'},
                  'unknown_parameter': 'synthetic-secret'}]
    try:
        validate_method_recipe(bind_document(arguments))
    except ValueError as error:
        assert 'synthetic-secret' not in str(error)
    else:
        raise AssertionError('an unknown bind parameter was not rejected')


def test_bind_without_a_following_download_all_is_rejected_as_dangling():
    ok, error, data = validate_recipe(yaml.safe_dump(
        bind_document([bind_options()])))
    assert not ok
    assert data is None
    assert 'dangling bind' in error
    assert 'bind_invoice_keys' in error
    assert '17' in error
    assert 'synthetic' in error


def test_dangling_bind_resolves_the_default_key_attribute():
    # The bind omits key_attribute (effective: the default) while the
    # following download_all carries a different one: no match.
    ok, error, _ = validate_recipe(yaml.safe_dump(
        bind_document([bind_options()], download_key_attribute='href')))
    assert not ok
    assert 'dangling bind' in error


def test_dangling_bind_resolves_the_explicit_key_attribute():
    ok, error, _ = validate_recipe(yaml.safe_dump(
        bind_document([bind_options(key_attribute='href')],
                      download_key_attribute='data-bc-invoice-key')))
    assert not ok
    assert 'dangling bind' in error


def test_download_all_before_the_bind_does_not_resolve_the_dangling_bind():
    steps = [
        {'step': 1, 'methods': [{'method': 'goto',
                                  'arguments': [{'url': 'https://synthetic.example'}]}]},
        {'step': 2, 'methods': [
            {'method': 'locator', 'arguments': [{'selector': 'a.invoice'}]},
            {'method': 'download_all', 'arguments': [{
                'key_attribute': 'data-bc-invoice-key', 'max_items': 2,
                'timeout_ms': 5000, 'event_window_ms': 20}]}]},
        {'step': 3, 'methods': [{'method': 'bind_invoice_keys',
                                  'arguments': [bind_options()]}]},
    ]
    ok, error, _ = validate_recipe(yaml.safe_dump(
        {'services': [{'serviceName': 'synthetic', 'steps': steps}]}))
    assert not ok
    assert 'dangling bind' in error
    assert 'step 3' in error


def test_get_by_id_and_locator_method_forms_validate():
    for methods in (
        [{'method': 'get_by_id', 'arguments': [{'id': 'invoice-download'}]},
         {'method': 'click'}],
        [{'method': 'locator', 'arguments': [{'selector': "a[href='/bills/1.pdf']"}]},
         {'method': 'click'}],
    ):
        ok, error, data = validate_recipe(yaml.safe_dump(document(methods)))
        assert ok, f'{methods}: {error}'
        assert data is not None


def test_chain_step_get_by_role_filter_first_validates():
    methods = [
        {'method': 'get_by_role',
         'arguments': [{'role': 'link'}, {'name': 'PDF'}, {'exact': True}]},
        {'method': 'filter', 'arguments': [{'has_text': 'Rechnung Juli'}]},
        {'method': 'first'},
        {'method': 'click'},
    ]
    ok, error, data = validate_recipe(yaml.safe_dump(document(methods)))
    assert ok, error
    assert data is not None


def document_options():
    return {
        'documents': {
            'container': 'table.invoices tbody tr',
            'fields': {
                'date': {'selector': 'td.date', 'format': '%d/%m/%Y'},
                'id': 'td.invoice-number',
                'link': 'a.invoice-download',
            },
        },
        'intent': {'strategy': 'all_unseen', 'sort_by': 'date', 'limit': 5},
    }


def install_documents_validator(monkeypatch, validator):
    import sys
    from types import ModuleType

    module = ModuleType('billcollector.documents')
    module.validate_options = validator
    monkeypatch.setitem(sys.modules, 'billcollector.documents', module)


def test_download_documents_delegates_to_the_pinned_validator(monkeypatch):
    calls = []
    install_documents_validator(monkeypatch, calls.append)
    options = document_options()
    validate_method_recipe(document([
        {'method': 'download_documents', 'arguments': [options]},
    ]))
    assert calls == [options]


def test_download_documents_validation_error_is_located_and_sanitized(monkeypatch):
    from billcollector.collection import CollectionError

    def reject(_options):
        raise CollectionError('invalid document options')

    install_documents_validator(monkeypatch, reject)
    options = document_options()
    options['documents']['container'] = 'synthetic-secret'
    with pytest.raises(ValueError) as caught:
        validate_method_recipe(document([
            {'method': 'download_documents', 'arguments': [options]},
        ]))
    text = str(caught.value)
    assert 'synthetic' in text and '17' in text
    assert 'download_documents' in text
    assert 'invalid document options' in text
    assert 'synthetic-secret' not in text


@pytest.mark.parametrize('arguments', [
    [],
    [document_options(), document_options()],
])
def test_download_documents_requires_exactly_one_option_object(monkeypatch, arguments):
    from billcollector.collection import CollectionError

    calls = []

    def reject(options):
        calls.append(options)
        raise CollectionError('download_documents requires one argument object')

    install_documents_validator(monkeypatch, reject)
    with pytest.raises(ValueError, match='download_documents'):
        validate_method_recipe(document([
            {'method': 'download_documents', 'arguments': arguments},
        ]))
    assert calls == [None]
