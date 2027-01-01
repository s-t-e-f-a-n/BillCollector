# -*- coding: utf-8 -*-
"""R1 safety contract: the closed method surface, control words, documents.

C3 (``methods.py``) validates the argument names and types of whatever
public Playwright attribute a recipe names - an open surface by design
(an ``Any``-returning call like ``evaluate`` re-opens the whole sync
API). This module inverts that: a deny-by-default allowlist for the
non-reserved methods, a word-boundary blocklist on locator-target
strings, and a deny-by-default document-extension allowlist for
downloads.

``recipes.validate_recipe`` runs the method-surface and control-word
checks as the safety contract (``invalid safety contract: ``); the runner
dispatch loop and the download chokepoint enforce the same constants at
runtime (defense in depth). The guarantee is mechanical - a closed
surface, no declared control target matching the blocklist, only
allowlisted document types archived - not a proof of portal semantics.
Expanding any set here is an explicit contract change (user decision).
"""

import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit

import tldextract

from .methods import _RESERVED as RESERVED_METHODS

# The non-reserved methods a recipe may name (R1, plan section 2.1):
# the baseline the shipped recipes use plus a curated read-only set.
# Everything else (evaluate, route, keyboard, mouse, request, drag_to,
# dblclick, hover, dispatch_event, set_checked, type,
# screenshot, ...) is rejected by the safety contract. A Playwright
# version bump does not auto-expand the surface: the allowlist is
# name-based, not derived from the installed package.
SAFETY_METHOD_ALLOWLIST = frozenset({
    # locators
    'locator', 'get_by_role', 'get_by_label', 'get_by_text', 'get_by_title',
    'get_by_placeholder', 'get_by_test_id', 'get_by_id',
    # chain-continuing
    'first', 'last', 'nth', 'filter', 'get', 'content_frame', 'frame_locator',
    # read-only
    'count', 'is_visible', 'inner_text', 'text_content', 'get_attribute',
    'input_value',
    # actions
    'click', 'fill', 'press', 'select_option',
    # page-level
    'goto', 'close',
})

# Reserved methods keep their own contracts and are outside the allowlist
# (the set is owned by methods.py so the two gates cannot drift).
PLAYWRIGHT_RESERVED = frozenset({'login', 'wait_user', 'expect_download'})

# The closed method surface of the schema's playwrightMethod definition:
# the allowlist plus the reserved methods that share its argument shape
# (the reserved collection methods have their own schema definitions).
PLAYWRIGHT_METHOD_SURFACE = SAFETY_METHOD_ALLOWLIST | PLAYWRIGHT_RESERVED

# The keys press may send (Enter, Tab and an exact OTP placeholder).
PRESS_KEY_ALLOWLIST = frozenset({'Enter', 'Tab', '{{OTP}}'})

# The locator methods whose targeting argument values are scanned for
# control words.
LOCATOR_METHODS = frozenset({
    'locator', 'get_by_role', 'get_by_label', 'get_by_text', 'get_by_title',
    'get_by_placeholder', 'get_by_test_id', 'get_by_id',
})

# The argument keys of LOCATOR_METHODS that carry a targeting string.
LOCATOR_TARGET_KEYS = frozenset({
    'text', 'name', 'label', 'title', 'placeholder', 'test_id', 'selector',
    'selector_or_locator', 'id',
})

# The arguments select_option may carry: one entry, by its visible label, so
# the control-word blocklist reads what the user would see. Hidden values and
# positions are refused.
SELECT_OPTION_KEYS = frozenset({'label', 'timeout'})

# Imperative/commitment control words in the provider languages (DE/EN/
# FR). Matching is case-insensitive whole-word: document nouns pass
# (Zahlung, payment), imperative verb controls are caught (Zahlen, pay).
# A legitimate collision (a real portal control sharing a seed word) is
# resolved by a contract revision of this set, never a per-recipe
# override.
CONTROL_WORD_BLOCKLIST = frozenset({
    # EN
    'pay', 'transfer', 'wire', 'remit', 'delete', 'remove', 'deactivate',
    'terminate',
    # DE
    'zahlen', 'überweisen', 'löschen', 'entfernen', 'deaktivieren', 'kündigen',
    # FR
    'payer', 'virement', 'supprimer', 'résilier', 'désactiver',
})

# The extensions a downloaded file may carry to enter the archive (R1,
# plan section 2.3). Deny-by-default: a missing or unknown extension is
# refused at the download chokepoint.
DOCUMENT_EXTENSION_ALLOWLIST = frozenset({'pdf', 'csv', 'xlsx', 'zip'})

ALLOW_INSECURE_HTTP_ENV = 'BC_RECIPE_ALLOW_INSECURE_HTTP'
_TLD_EXTRACT = tldextract.TLDExtract(suffix_list_urls=())
_LOCAL_HOSTNAMES = frozenset({
    'localhost', 'host.docker.internal', 'metadata.google.internal',
})


def _step_entries(step, service_name):
    """Yield ``(service_name, step_number, method_entry)`` for one step
    and its nested steps, submit, and login phases (the same tree C3
    visits)."""
    if not isinstance(step, dict):
        return
    for entry in step.get('methods') or []:
        if isinstance(entry, dict):
            yield service_name, step.get('step'), entry
    for child in step.get('steps') or []:
        yield from _step_entries(child, service_name)
    if 'submit' in step and isinstance(step.get('submit'), dict):
        yield from _step_entries(step['submit'], service_name)
    for phase in step.get('phases') or []:
        if not isinstance(phase, dict):
            continue
        for child in phase.get('steps') or []:
            yield from _step_entries(child, service_name)
        if 'submit' in phase and isinstance(phase['submit'], dict):
            yield from _step_entries(phase['submit'], service_name)


def _method_entries(recipe):
    """Yield every method entry of the recipe (all services and steps,
    nested and login phases included)."""
    if not isinstance(recipe, dict):
        return
    for service in recipe.get('services') or []:
        if not isinstance(service, dict):
            continue
        service_name = service.get('serviceName')
        for step in service.get('steps') or []:
            yield from _step_entries(step, service_name)


def recipe_method_names(recipe):
    """The set of method names the recipe uses (every step of every
    service, nested and login phases included) - the audit and
    drift-detector surface."""
    names = set()
    for _service, _step, entry in _method_entries(recipe):
        name = entry.get('method')
        if isinstance(name, str):
            names.add(name)
    return names


def _press_keys(entry):
    """The key names a press entry sends: the positional string form
    (``[Enter]``) or the option values of the argument objects; non-
    string values yield no key."""
    arguments = entry.get('arguments')
    if not isinstance(arguments, list):
        return []
    keys = []
    for arg in arguments:
        if isinstance(arg, str):
            keys.append(arg)
        elif isinstance(arg, dict):
            keys.extend(value for value in arg.values()
                        if isinstance(value, str))
    return keys


def check_select_option(arguments):
    """select_option picks exactly one entry by its visible label."""
    options = {}
    for argument in arguments if isinstance(arguments, list) else [None]:
        if not isinstance(argument, dict):
            raise ValueError('select_option requires a label argument')
        options.update(argument)
    label = options.get('label')
    if (options.keys() - SELECT_OPTION_KEYS
            or not isinstance(label, str) or not label.strip()):
        raise ValueError(
            'select_option accepts only one non-empty label and a timeout')


def validate_safety_method_surface(recipe):
    """The closed method surface (R1): every non-reserved method a recipe
    names must be in ``SAFETY_METHOD_ALLOWLIST``, press may only send
    the allowed keys and select_option may only name a visible label.
    Reserved methods keep their own contracts and pass through. Raises
    ``ValueError`` with a structured location (service, step, method);
    diagnostics never contain argument values."""
    for service_name, step_number, entry in _method_entries(recipe):
        name = entry.get('method')
        if not isinstance(name, str) or name in RESERVED_METHODS:
            continue
        location = f'service {service_name}, step {step_number}, method {name}'
        if name not in SAFETY_METHOD_ALLOWLIST:
            raise ValueError(
                f'{location}: method is not in the safety allowlist')
        if name == 'press':
            for key in _press_keys(entry):
                if key not in PRESS_KEY_ALLOWLIST:
                    raise ValueError(
                        f'{location}: press key outside the allowed set')
        if name == 'select_option':
            try:
                check_select_option(entry.get('arguments'))
            except ValueError as error:
                raise ValueError(f'{location}: {error}') from None


def _refuse_control_word(service_name, step_number, name, key, value):
    """Raise the structured control-word refusal (service, step, method,
    argument key, the matched word - never the full argument value)."""
    for word in sorted(CONTROL_WORD_BLOCKLIST):
        if re.search(rf'\b{re.escape(word)}\b', value, re.IGNORECASE):
            raise ValueError(
                f'service {service_name}, step {step_number}, '
                f'method {name}, argument {key}: control word '
                f"'{word}' in the locator target")


def _document_selectors(options):
    if not isinstance(options, dict):
        return
    documents = options.get('documents')
    if not isinstance(documents, dict):
        return
    container = documents.get('container')
    if isinstance(container, str):
        yield container
    fields = documents.get('fields')
    if not isinstance(fields, dict):
        return
    for name in ('date', 'id', 'link'):
        target = fields.get(name)
        if isinstance(target, str):
            yield target
        elif isinstance(target, dict) and isinstance(target.get('selector'), str):
            yield target['selector']


def validate_control_words(recipe):
    """The control-word blocklist (R1): the targeting argument values of
    the locator methods, and the label select_option picks, must not name
    a dangerous control. Matching is
    case-insensitive whole-word; the diagnostic names the argument key
    and the matched word, never the full argument value. The
    bind_invoice_keys locator.selector is a targeting string nested in
    the argument object (the C3a security posture: the closed-surface
    guarantee scans all targeting selectors). Out of scope: fill/press
    values, step descriptions, wait_user prompts, the login success
    locator, the wait_user until locator (observation, not a click
    target)."""
    for service_name, step_number, entry in _method_entries(recipe):
        name = entry.get('method')
        arguments = entry.get('arguments')
        if not isinstance(arguments, list):
            continue
        if name == 'download_documents':
            for arg in arguments:
                for selector in _document_selectors(arg):
                    _refuse_control_word(service_name, step_number, name, 'selector', selector)
            continue
        if name in {'download_filtered_rows', 'download_dialog_rows'}:
            if name == 'download_dialog_rows':
                from .dialog_rows import selectors
            else:
                from .filtered_rows import selectors

            for arg in arguments:
                for selector in selectors(arg):
                    _refuse_control_word(service_name, step_number, name, 'selector', selector)
            continue
        if name == 'bind_invoice_keys':
            for arg in arguments:
                if not isinstance(arg, dict):
                    continue
                locator = arg.get('locator')
                if not isinstance(locator, dict):
                    continue
                selector = locator.get('selector')
                if isinstance(selector, str):
                    _refuse_control_word(service_name, step_number, name,
                                         'locator.selector', selector)
            continue
        if name not in LOCATOR_METHODS and name != 'select_option':
            continue
        for arg in arguments:
            if not isinstance(arg, dict):
                continue
            for key, value in arg.items():
                if key not in LOCATOR_TARGET_KEYS or not isinstance(value, str):
                    continue
                _refuse_control_word(service_name, step_number, name, key, value)


def _env_enabled(name):
    return os.environ.get(name) == '1'


def _http_url(value, location):
    if (not isinstance(value, str) or not value
            or any(ord(character) < 33 or ord(character) == 127
                   for character in value)):
        raise ValueError(f'{location}: invalid URL')
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(f'{location}: invalid URL') from None
    scheme = parsed.scheme.lower()
    if (scheme not in {'http', 'https'} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError(f'{location}: invalid URL')
    host = parsed.hostname.rstrip('.').lower()
    if not host or any(character in host for character in '/\\@%'):
        raise ValueError(f'{location}: invalid URL')
    try:
        host = host.encode('idna').decode('ascii')
    except UnicodeError:
        raise ValueError(f'{location}: invalid URL') from None
    address = _ip_address(host)
    if address is not None:
        host = address.compressed
    if port is None:
        port = 443 if scheme == 'https' else 80
    return parsed, scheme, host, port


def _ip_address(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        if ':' in host:
            return None
        try:
            packed = socket.inet_aton(host)
            return ipaddress.ip_address(socket.inet_ntoa(packed))
        except (OSError, ValueError):
            return None


def _forbidden_ip(address):
    return (address.is_unspecified or address.is_multicast
            or address.is_reserved or not address.is_global)


def validate_goto_url(url, location='goto', *, allow_insecure_http=None):
    """Enforce the recipe navigation destination policy without network I/O."""
    parsed, scheme, host, port = _http_url(url, location)
    if allow_insecure_http is None:
        allow_insecure_http = _env_enabled(ALLOW_INSECURE_HTTP_ENV)
    if scheme == 'http' and not allow_insecure_http:
        raise ValueError(f'{location}: goto requires https unless explicitly allowed')
    local_hostname = (host in _LOCAL_HOSTNAMES
                      or any(host.endswith(f'.{name}') for name in _LOCAL_HOSTNAMES))
    address = _ip_address(host)
    if local_hostname or (address is not None and _forbidden_ip(address)):
        raise ValueError(f'{location}: goto destination is local or private')
    return parsed


def iter_goto_urls(recipe):
    """Yield ``(service, step, url)`` for every original goto argument."""
    for service_name, step_number, entry in _method_entries(recipe):
        if entry.get('method') != 'goto':
            continue
        for argument in entry.get('arguments') or []:
            if isinstance(argument, dict) and 'url' in argument:
                yield service_name, step_number, argument['url']


def validate_goto_recipe(recipe):
    """Apply the destination policy to every original goto argument."""
    for service_name, step_number, url in iter_goto_urls(recipe):
        location = (f'service {service_name}, step {step_number}, '
                    'method goto')
        validate_goto_url(url, location)


def _registrable_domain(host):
    if _ip_address(host) is not None:
        return ''
    return _TLD_EXTRACT(host).top_domain_under_public_suffix


def ensure_credential_origin(target_url, item_uris):
    """Fail closed unless the target origin matches a provider item URI."""
    if isinstance(item_uris, str):
        item_uris = (item_uris,)
    if not item_uris:
        raise ValueError('credential input refused: provider item has no URI')
    try:
        _parsed, target_scheme, target_host, target_port = _http_url(
            target_url, 'credential target')
        candidates = [_http_url(uri, 'provider URI') for uri in item_uris]
        target_domain = _registrable_domain(target_host)
        candidate_domains = [_registrable_domain(candidate[2])
                             for candidate in candidates]
    except (TypeError, ValueError, UnicodeError):
        raise ValueError(
            'credential input refused: invalid target or provider URI') from None
    for (_parsed, scheme, host, port), domain in zip(candidates, candidate_domains):
        if scheme != target_scheme or port != target_port:
            continue
        if host == target_host:
            return
        if target_domain and domain and domain == target_domain:
            return
    raise ValueError(
        'credential input refused: target origin does not match provider item URIs')


def ensure_credential_target(target, item_uris, page=None):
    """Resolve the actual target frame URL and enforce credential binding."""
    url = None
    if target is page:
        url = getattr(page, 'url', None)
    if not isinstance(url, str) or not url:
        url = getattr(target, 'url', None)
    if not isinstance(url, str) or not url:
        evaluate = getattr(target, 'evaluate', None)
        if callable(evaluate):
            url = evaluate(
                '(element) => element.ownerDocument.defaultView.location.href')
    if not isinstance(url, str) or not url:
        raise ValueError(
            'credential input refused: target frame origin is unavailable')
    ensure_credential_origin(url, item_uris)


def check_document_extension(filename):
    """The document allowlist (R1): the extension of a download's
    suggested filename must be in ``DOCUMENT_EXTENSION_ALLOWLIST``
    (deny-by-default: a missing or unknown extension is refused).
    Returns the lower-case extension; raises ``ValueError`` with the
    structured refusal otherwise."""
    if not isinstance(filename, str) or not filename:
        raise ValueError(
            "download refused: extension '<none>' not in the document "
            "allowlist")
    ext = os.path.splitext(filename)[1].lstrip('.').lower()
    if ext not in DOCUMENT_EXTENSION_ALLOWLIST:
        raise ValueError(
            f"download refused: extension '{ext or '<none>'}' not in the "
            "document allowlist")
    return ext
