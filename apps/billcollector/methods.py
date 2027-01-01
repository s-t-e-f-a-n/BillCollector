"""C3: inspect the installed sync API without starting Playwright or a browser.

Signatures, annotations and properties come from the pinned package. No method
list is maintained here. Reserved actions retain their separate contracts.
"""

import collections.abc
import inspect
from functools import lru_cache
from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints, is_typeddict

from playwright import sync_api
from playwright.sync_api import Page

from .collection import CollectionError, DEFAULT_BIND_KEY_ATTRIBUTE

_RESERVED = frozenset({'login', 'wait_user', 'expect_download',
                       'click_until_absent', 'download_all', 'replacement_calendar',
                       'bourse_direct', 'bind_invoice_keys', 'download_filtered_rows',
                       'download_dialog_rows', 'download_documents'})
_UNTIL = (('role', 'get_by_role'), ('test_id', 'get_by_test_id'),
          ('placeholder', 'get_by_placeholder'), ('label', 'get_by_label'),
          ('text', 'get_by_text'), ('selector', 'locator'))


@lru_cache(maxsize=None)
def _attribute(owner, name):
    # Primitive and collection results may end a chain, but their Python
    # methods are outside the public Playwright recipe contract.
    if not getattr(owner, '__module__', '').startswith('playwright.'):
        return None
    if name.startswith('_'):
        return None
    attribute = inspect.getattr_static(owner, name, None)
    if attribute is None:
        return None
    target = attribute.fget if isinstance(attribute, property) else attribute
    try:
        hints = get_type_hints(target)
    except (TypeError, NameError):
        hints = {}
    return attribute, hints


def _return_types(annotation):
    if get_origin(annotation) in (Union, UnionType):
        return {item for arg in get_args(annotation) for item in _return_types(arg)}
    if annotation is Any:
        # An evaluate() result has no statically known type. Permit public sync
        # API continuations without inventing a fixed list of browser methods.
        return {value for value in vars(sync_api).values()
                if inspect.isclass(value) and value.__module__.startswith('playwright.')}
    return {get_origin(annotation) or annotation}


def _matches(value, annotation):
    """Check YAML values against Playwright annotations, including TypedDicts."""
    if annotation is Any:
        return True
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (Union, UnionType):
        return any(_matches(value, arg) for arg in args)
    if origin is Literal:
        # Syntax was checked by the shared variable gate. Its string result
        # cannot be compared to an enum until credentials/dates are resolved.
        if isinstance(value, str) and '{{' in value:
            return any(isinstance(arg, str) for arg in args)
        return any(type(value) is type(arg) and value == arg for arg in args)
    if annotation in (int, float):
        return type(value) in ((int, float) if annotation is float else (int,))
    if is_typeddict(annotation):
        fields = get_type_hints(annotation)
        return (isinstance(value, dict)
                and annotation.__required_keys__ <= value.keys() <= fields.keys()
                and all(_matches(item, fields[key]) for key, item in value.items()))
    if origin in (list, tuple, collections.abc.Sequence):
        return (isinstance(value, (list, tuple))
                and all(_matches(item, args[0]) for item in value))
    if origin in (dict, collections.abc.Mapping):
        return (isinstance(value, dict)
                and all(_matches(key, args[0]) and _matches(item, args[1])
                        for key, item in value.items()))
    if origin is collections.abc.Callable:
        return callable(value)
    try:
        return isinstance(value, origin or annotation)
    except TypeError:
        return False


def _kwargs(arguments):
    if not isinstance(arguments, list) or any(not isinstance(arg, dict) for arg in arguments):
        raise ValueError('arguments must be a list of option objects')
    return {key: value for arg in arguments for key, value in arg.items()}


def _check_arguments(attribute, hints, arguments):
    if not callable(attribute):
        if arguments:
            raise ValueError('property does not accept arguments')
        return
    signature = inspect.signature(attribute)
    # C3 retains positional press keys in login submit chains.
    positional = (arguments in (['Enter'], ['{{OTP}}'])
                  and attribute.__name__ == 'press')
    kwargs = {} if positional else _kwargs(arguments)
    try:
        signature.bind(None, *(arguments if positional else []), **kwargs)
    except TypeError:
        raise ValueError('missing or unsupported argument name') from None
    parameters = signature.parameters
    for key, value in kwargs.items():
        if key == 'self' or key not in parameters:
            raise ValueError('unsupported argument name')
        annotation = hints.get(key, Any)
        if not _matches(value, annotation):
            raise ValueError('unsupported argument type or literal')


def _wait_user(arguments):
    options = _kwargs(arguments)
    if options.keys() - {'prompt', 'until'}:
        raise ValueError('unsupported wait_user argument name')
    if 'prompt' in options and not isinstance(options['prompt'], str):
        raise ValueError('wait_user prompt must be a string')
    if 'until' not in options:
        return
    until = options['until']
    if not isinstance(until, dict):
        raise ValueError('wait_user until must be a locator object')
    name, kwargs = locator_arguments(until)
    attribute, hints = _attribute(Page, name)
    _check_arguments(attribute, hints, [kwargs])


def locator_arguments(until):
    """Resolve C3 locator keys to the installed Playwright keyword names."""
    if not isinstance(until, dict):
        raise ValueError('until must be a locator object')
    for key, name in _UNTIL:
        if key in until:
            kwargs = dict(until)
            if key in {'placeholder', 'label'}:
                if 'text' in kwargs:
                    raise ValueError('until has conflicting locator keys')
                kwargs['text'] = kwargs.pop(key)
            return name, kwargs
    raise ValueError('until requires a recognized locator key')


def _bind_text(value, field):
    """One non-empty string field of the bind_invoice_keys option object."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'bind_invoice_keys {field} must be a non-empty string')


def _validate_bind_invoice_keys(arguments):
    """The bind_invoice_keys argument contract (C3a): exactly one option
    object with every parameter typed; the diagnostics carry the
    structured location, never the option values."""
    if not isinstance(arguments, list) or len(arguments) != 1 \
            or not isinstance(arguments[0], dict):
        raise ValueError('bind_invoice_keys requires exactly one argument object')
    options = arguments[0]
    if options.keys() - {'locator', 'key_from', 'key_format', 'key_attribute',
                         'require_key', 'require_unique', 'rebind_on_change',
                         'expand', 'incomplete_if', 'allow_empty'}:
        raise ValueError('bind_invoice_keys argument has an unknown key')
    locator = options.get('locator')
    if not isinstance(locator, dict) or locator.keys() - {'selector'}:
        raise ValueError('bind_invoice_keys locator must be a selector object')
    _bind_text(locator.get('selector'), 'locator.selector')
    key_from = options.get('key_from')
    if not isinstance(key_from, dict) \
            or sum(key in key_from for key in ('row_cell', 'cell_selector')) != 1:
        raise ValueError('bind_invoice_keys key_from requires exactly one of '
                         'row_cell or cell_selector')
    if 'row_cell' in key_from:
        index = key_from['row_cell']
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError('bind_invoice_keys row_cell must be a non-negative integer')
    else:
        _bind_text(key_from.get('cell_selector'), 'key_from.cell_selector')
    if 'row_selector' in key_from:
        if 'cell_selector' not in key_from:
            raise ValueError('bind_invoice_keys row_selector requires cell_selector')
        _bind_text(key_from['row_selector'], 'key_from.row_selector')
    if 'key_format' in options and options['key_format'] not in ('raw', 'month_year'):
        raise ValueError('bind_invoice_keys key_format must be raw or month_year')
    if 'key_attribute' in options:
        _bind_text(options['key_attribute'], 'key_attribute')
    for flag in ('require_key', 'require_unique', 'rebind_on_change', 'allow_empty'):
        if flag in options and not isinstance(options[flag], bool):
            raise ValueError(f'bind_invoice_keys {flag} must be a boolean')
    if 'expand' in options:
        expand = options['expand']
        if not isinstance(expand, dict) \
                or expand.keys() - {'selector', 'class_from', 'class_to'}:
            raise ValueError('bind_invoice_keys expand must be a class replacement object')
        for field in ('selector', 'class_from', 'class_to'):
            _bind_text(expand.get(field), f'expand.{field}')
    if 'incomplete_if' in options:
        guard = options['incomplete_if']
        if not isinstance(guard, dict) or guard.keys() - {'selector'}:
            raise ValueError('bind_invoice_keys incomplete_if must be a selector object')
        _bind_text(guard.get('selector'), 'incomplete_if.selector')


def _bind_key_attribute(entry):
    """The effective key_attribute of a bind entry (the C3a default when
    omitted); the entry's options were already validated by the visit pass."""
    arguments = entry.get('arguments')
    options = arguments[0] if isinstance(arguments, list) and arguments \
        and isinstance(arguments[0], dict) else {}
    return options.get('key_attribute') or DEFAULT_BIND_KEY_ATTRIBUTE


def _following_download_all(steps, key_attribute):
    """Whether a later step carries a download_all on the same key_attribute."""
    for step in steps:
        if not isinstance(step, dict):
            continue
        for entry in step.get('methods') or []:
            if not isinstance(entry, dict) or entry.get('method') != 'download_all':
                continue
            arguments = entry.get('arguments')
            if not isinstance(arguments, list):
                continue
            for arg in arguments:
                if isinstance(arg, dict) and arg.get('key_attribute') == key_attribute:
                    return True
    return False


def _check_dangling_binds(recipe):
    """The cross-step bind rule (C3a): every top-level bind_invoice_keys
    step must be followed by a download_all step in the same service
    carrying the same effective key_attribute - a bind with nothing to
    consume its keys is dangling and meaningless."""
    for service in recipe.get('services', []):
        if not isinstance(service, dict):
            continue
        steps = service.get('steps')
        if not isinstance(steps, list):
            continue
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            for entry in step.get('methods') or []:
                if not isinstance(entry, dict) \
                        or entry.get('method') != 'bind_invoice_keys':
                    continue
                if not _following_download_all(
                        steps[index + 1:], _bind_key_attribute(entry)):
                    raise ValueError(
                        f"service {service.get('serviceName')}, "
                        f"step {step.get('step')}, method bind_invoice_keys: "
                        "no following download_all with the same "
                        "key_attribute (dangling bind)")


def validate_method_recipe(recipe):
    """Shared UI/run-start gate; diagnostics never contain argument values."""
    from .bourse_direct_boundary import prepare

    try:
        prepare(recipe)
    except ValueError as error:
        def locate(service, step):
            if any(entry.get('method') == 'bourse_direct'
                   for entry in step.get('methods', [])):
                return service, step
            for child in step.get('steps', []):
                found = locate(service, child)
                if found:
                    return found
            if step.get('submit'):
                found = locate(service, step['submit'])
                if found:
                    return found
            for phase in step.get('phases', []):
                found = locate(service, phase)
                if found:
                    return found
            return None

        for service in recipe.get('services', []):
            for step in service.get('steps', []):
                found = locate(service, step)
                if found:
                    owner, action = found
                    raise ValueError(
                        f"service {owner.get('serviceName')}, step {action.get('step')}, "
                        f"method bourse_direct: {error}") from None
        raise

    def visit(step, service):
        owners = {Page}
        for entry in step.get('methods', []):
            name = entry['method']
            location = f'service {service}, step {step["step"]}, method {name}'
            try:
                arguments = entry.get('arguments', [])
                if name == 'wait_user':
                    _wait_user(arguments)
                    continue
                if name == 'expect_download':
                    if arguments:
                        raise ValueError('expect_download does not accept arguments')
                    continue
                if name == 'replacement_calendar':
                    from .calendar import validate_options
                    options = arguments[0] if len(arguments) == 1 else None
                    validate_options(options)
                if name == 'download_filtered_rows':
                    from .filtered_rows import validate_options
                    validate_options(arguments[0] if len(arguments) == 1 else None)
                if name == 'download_dialog_rows':
                    from .dialog_rows import validate_options
                    validate_options(arguments[0] if len(arguments) == 1 else None)
                if name == 'download_documents':
                    from .documents import validate_options
                    validate_options(arguments[0] if len(arguments) == 1 else None)
                if name == 'bind_invoice_keys':
                    _validate_bind_invoice_keys(arguments)
                if name in _RESERVED:
                    continue
                if name == 'get_by_id':
                    kwargs = _kwargs(arguments)
                    if set(kwargs.keys()) != {'id'} or not isinstance(kwargs['id'], str):
                        raise ValueError('get_by_id requires a single string id argument')
                    if not any(_attribute(owner, 'locator') is not None for owner in owners):
                        raise ValueError('unknown public Playwright attribute')
                    owners = {sync_api.Locator}
                    continue
                following, failures = set(), []
                for owner in owners:
                    found = _attribute(owner, name)
                    if found is None:
                        continue
                    attribute, hints = found
                    try:
                        _check_arguments(attribute, hints, arguments)
                    except ValueError as error:
                        failures.append(str(error))
                        continue
                    result = hints.get('return', Any)
                    for target in _return_types(result):
                        following.add(owner if target is type(None) else target)
                if not following:
                    raise ValueError(failures[0] if failures else
                                     'unknown public Playwright attribute')
                owners = following
            except (ValueError, CollectionError) as error:
                raise ValueError(f'{location}: {error}') from None
        for child in step.get('steps', []):
            visit(child, service)
        if 'submit' in step:
            visit(step['submit'], service)
        for phase in step.get('phases', []):
            for child in phase.get('steps', []):
                visit(child, service)
            visit(phase['submit'], service)

    for service in recipe.get('services', []):
        for step in service.get('steps', []):
            visit(step, service['serviceName'])
    _check_dangling_binds(recipe)
