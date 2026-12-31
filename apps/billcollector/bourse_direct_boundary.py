"""One agreed catalog adapter, with native login/date/download ownership.

The catalog module is trusted application code, not a sandboxed plugin.
Preflight reads the literal CHAINS and statement-support declarations without
executing the module. No import, discovery, registration, recipe-selected path
or alternate credential engine is provided.
"""

import ast
import copy
import inspect
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import config, pacing
from .collection import CollectionError
from .interrupt import RunInterrupted

ACTION = 'bourse_direct'
IDENTITY = {'query_parameters': ['nc', 'type', 'year', 'month', 'day']}
STATEMENT_IDENTITY = {'query_parameters': ['nc', 'type', 'dt']}
_MAX_BODY = 20 * 1024 * 1024


def _document(chains):
    return {'services': [{'serviceName': 'BourseDirect adapter', 'steps': [
        {'step': index, 'methods': chain}
        for index, chain in enumerate(chains.values(), 1)]}]}


def _validate_chains(chains):
    from .methods import _RESERVED, validate_method_recipe

    if not isinstance(chains, dict) or not chains or len(chains) > 64:
        raise ValueError('adapter requires 1..64 named chains')
    for name, chain in chains.items():
        if (not isinstance(name, str) or not name.isidentifier()
                or not isinstance(chain, list) or not 1 <= len(chain) <= 16):
            raise ValueError('adapter chain declaration is invalid')
        for entry in chain:
            if (not isinstance(entry, dict) or set(entry) - {'method', 'arguments'}
                    or not isinstance(entry.get('method'), str)
                    or entry['method'] in _RESERVED):
                raise ValueError('adapter chains require public Playwright methods only')
    validate_method_recipe(_document(chains))


@dataclass(frozen=True)
class Candidate:
    source: bytes
    chains: dict


def _declarations(tree, name):
    return [node.value for node in tree.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == name
                    for target in node.targets)]


def candidate(*, statements=False):
    """Freeze source without executing catalog code at load/save/run start."""
    try:
        path = config.RECIPE_DIR / 'bourse_direct_adapter.py'
        metadata = path.stat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError('adapter catalog must be runtime-owned and not group/world-writable')
        source = path.read_bytes()
        if len(source) > 256 * 1024:
            raise ValueError
        tree = ast.parse(source)
        declarations = _declarations(tree, 'CHAINS')
        if len(declarations) != 1:
            raise ValueError
        chains = ast.literal_eval(declarations[0])
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == 'collect']
        if (len(functions) != 1 or functions[0].decorator_list
                or [arg.arg for arg in functions[0].args.args] != ['api', 'options']
                or functions[0].args.defaults or functions[0].args.posonlyargs
                or functions[0].args.kwonlyargs or functions[0].args.vararg
                or functions[0].args.kwarg):
            raise ValueError
    except ValueError as error:
        if str(error).startswith('adapter catalog must be'):
            raise
        raise ValueError('fixed catalog adapter source or literal CHAINS is invalid') from None
    except (OSError, SyntaxError, TypeError, RecursionError):
        raise ValueError('fixed catalog adapter source or literal CHAINS is invalid') from None
    if statements:
        support = _declarations(tree, 'SUPPORTS_STATEMENTS')
        if (len(support) != 1 or not isinstance(support[0], ast.Constant)
                or support[0].value is not True):
            raise ValueError('fixed catalog adapter does not support monthly statements')
    _validate_chains(chains)
    # These are also installed Playwright calls. Check them before resources.
    _validate_chains({'read': [
        {'method': 'context'}, {'method': 'request'},
        {'method': 'get', 'arguments': [{'url': 'https://example.invalid',
                                       'max_redirects': 0, 'timeout': 1}]},
        {'method': 'body'}]})
    return Candidate(source, chains)


def validate_options(options):
    required = {'account_type', 'max_months', 'max_items', 'timeout_ms'}
    if (not isinstance(options, dict)
            or set(options) - {'collect_statements'} != required
            or options['account_type'] not in ('PEA', 'PEA-PME')
            or type(options.get('collect_statements', False)) is not bool):
        raise ValueError('adapter requires one supported account type and fixed bounds')
    for name, maximum in [('max_months', 120), ('max_items', 200), ('timeout_ms', 7_200_000)]:
        if type(options[name]) is not int or not 1 <= options[name] <= maximum:
            raise ValueError('adapter bound is invalid')


def prepare(recipe):
    """One standalone collection after native final-session proof, one service."""
    found = []

    def visit(step, top=False):
        if any(entry.get('method') == ACTION for entry in step.get('methods', [])):
            if (not top or len(step['methods']) != 1 or step.get('graceful', False)
                    or any(key in step for key in ('steps', 'submit', 'phases'))
                    or step.get('notice_identity') != IDENTITY):
                raise ValueError('adapter requires one standalone notice collection step')
            arguments = step['methods'][0].get('arguments', [])
            if len(arguments) != 1:
                raise ValueError('adapter requires one options object')
            validate_options(arguments[0])
            found.append(step)
        for child in step.get('steps', []):
            visit(child)
        if 'submit' in step:
            visit(step['submit'])
        for phase in step.get('phases', []):
            visit(phase)

    services = recipe.get('services', [])
    for service in services:
        for step in service.get('steps', []):
            visit(step, True)
    if not found:
        return None
    if len(found) != 1 or len(services) != 1:
        raise ValueError('adapter requires one service and one collection per task')
    from .login import is_login

    ordered = sorted(services[0]['steps'], key=lambda step: step['step'])
    before = ordered[:ordered.index(found[0])]
    if sum(is_login(step) for step in ordered) != 1 or not any(is_login(step) for step in before):
        raise ValueError('adapter requires a preceding native login with final-session proof')
    options = found[0]['methods'][0]['arguments'][0]
    return candidate(statements=options.get('collect_statements', False))


class Original:
    def __init__(self, body, url, filename):
        self.body, self.url, self.suggested_filename = body, url, filename

    def save_as(self, path):
        Path(path).write_bytes(self.body)


def _data(value):
    """Return data only; do not hand the adapter an unchecked browser object."""
    if value is None or type(value) in (str, int, float, bool, bytes):
        return value
    if isinstance(value, (list, tuple)):
        return [_data(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _data(item) for key, item in value.items()}
    raise CollectionError('adapter chain must return data, not a browser object')


class Acquisition:
    """Capabilities for the fixed adapter. No vault, DB or login callback."""

    def __init__(self, ctx, spec, options, save_download, pace=None):
        from .calendar import _months

        validate_options(options)
        self.dates = ctx.bcs.date_context
        self.months = tuple(_months(self.dates, options['max_months']))
        self._page, self._context = ctx.page, ctx.context
        self._chains, self._save = copy.deepcopy(spec.chains), save_download
        self._deadline = time.monotonic() + options['timeout_ms'] / 1000
        self._maximum, self._offered, self._saved, self._reads = options['max_items'], 0, 0, 0
        self._statements_enabled = options.get('collect_statements', False)
        self._statement_periods = None
        self._submitted_periods = set()
        self._pace = pace or (lambda kind, timeout_ms: pacing.wait_for_candidate(
            ctx, kind, timeout_ms))
        self._origin = self._origin_of(ctx.page.url.split('#', 1)[0])

    @staticmethod
    def _origin_of(url):
        try:
            parts = urlsplit(url)
            if (parts.scheme not in ('http', 'https') or not parts.hostname
                    or parts.username is not None or parts.password is not None
                    or parts.fragment):
                raise ValueError
            return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)
        except (ValueError, TypeError):
            raise CollectionError('adapter source origin is invalid') from None

    def remaining_ms(self):
        remaining = int((self._deadline - time.monotonic()) * 1000)
        if remaining < 1:
            raise CollectionError('adapter total deadline expired')
        return remaining

    def _pace_dispatch(self, kind):
        self._pace(kind, self.remaining_ms())
        self.remaining_ms()

    def offered(self, count, *, statements=False):
        """Count every offered item, including repeats, before reading a month."""
        self.remaining_ms()
        if type(count) is not int or count < 0 or self._offered + count > self._maximum:
            raise CollectionError('adapter offered item limit exceeded')
        if statements:
            if not self._statements_enabled or self._statement_periods is not None:
                raise CollectionError('adapter statement inventory is not permitted')
            self._statement_periods = count
        self._offered += count

    def call(self, name, *, paced=False, **arguments):
        """Use one declared C3 chain; dynamic kwargs replace its last arguments."""
        if name not in self._chains:
            raise CollectionError('adapter chain is not declared')
        if not isinstance(paced, bool):
            raise CollectionError('adapter pacing flag is invalid')
        chain = copy.deepcopy(self._chains[name])
        if arguments:
            chain[-1]['arguments'] = [arguments]
        _validate_chains({name: chain})
        previous, result = self._page, None
        for index, entry in enumerate(chain):
            remaining = self.remaining_ms()
            method = getattr(previous, entry['method'])
            args = entry.get('arguments', [])
            positional = ['Enter'] if args == ['Enter'] else []
            kwargs = {key: value for item in ([] if positional else args)
                      for key, value in item.items()}
            if paced and index == len(chain) - 1:
                self._pace_dispatch('document')
                remaining = self.remaining_ms()
            # A zero timeout means unbounded in Playwright. Replace it here.
            if callable(method) and 'timeout' in inspect.signature(method).parameters:
                kwargs['timeout'] = min(kwargs.get('timeout') or remaining, remaining)
            result = method(*positional, **kwargs) if callable(method) else method
            previous = result if result is not None else previous
        self.remaining_ms()
        return _data(result)

    def read(self, url, *, pdf=False, paced=None):
        """Read unchanged bytes through the current authenticated request context."""
        if paced is not None and not isinstance(paced, bool):
            raise CollectionError('adapter pacing flag is invalid')
        if self._origin_of(url) != self._origin or len(url) > 16384:
            raise CollectionError('adapter request origin changed')
        if self._reads >= self._maximum * 2:
            raise CollectionError('adapter request limit exceeded')
        if pdf or paced is True:
            self._pace_dispatch('document')
        self._reads += 1
        response = self._context.request.get(
            url, max_redirects=0, timeout=min(30_000, self.remaining_ms()))
        try:
            if response.status != 200 or response.url != url:
                raise CollectionError('adapter response is not proven')
            body = response.body()
            self.remaining_ms()
            if (not body or len(body) > _MAX_BODY
                    or (pdf and not body.startswith(b'%PDF-'))):
                raise CollectionError('adapter original response is invalid')
            return body
        finally:
            response.dispose()

    def submit_statement_period(self, chain_name, url, *, account, period):
        """Submit one proved period in the authenticated iframe and return the response bytes."""
        chain = self._chains.get(chain_name, ())
        if any(not isinstance(value, str) or not 1 <= len(value) <= 128
               for value in (account, period)):
            raise CollectionError('adapter statement form values are invalid')
        if (self._statement_periods is None or period in self._submitted_periods
                or len(self._submitted_periods) >= self._statement_periods
                or [entry['method'] for entry in chain]
                != ['frame_locator', 'locator', 'select_option']):
            raise CollectionError('adapter statement submission is not permitted')
        if self._origin_of(url) != self._origin or len(url) > 16384:
            raise CollectionError('adapter statement submission origin changed')
        selector = chain[0]['arguments'][0]['selector']
        handle = self._page.locator(selector).element_handle(timeout=self.remaining_ms())
        try:
            frame = handle.content_frame()
        finally:
            handle.dispose()
        frame_url = frame.url if frame is not None else ''
        if frame is None or self._origin_of(frame_url) != self._origin:
            raise CollectionError('adapter statement frame is not authenticated')
        locator_args = {key: value for arguments in chain[1]['arguments']
                        for key, value in arguments.items()}
        form_control = frame.locator(locator_args.pop('selector_or_locator'), **locator_args)

        expected_fields = {'nc': [account], 'RlvCombo': [period]}
        sent = rejected = complete = accepting = False
        session = self._context.new_cdp_session(self._page)
        try:
            def frame_ids(tree):
                node = tree['frame']
                if node['url'] == frame_url:
                    yield node['id']
                for child in tree.get('childFrames', ()):
                    yield from frame_ids(child)

            owners = list(frame_ids(session.send('Page.getFrameTree')['frameTree']))
            if len(owners) != 1:
                raise CollectionError('adapter statement frame is ambiguous')
            owner = owners[0]

            def continue_submission(event):
                nonlocal sent, rejected
                params = {'requestId': event['requestId']}
                request = event['request']
                if (event['frameId'] != owner or event['resourceType'] != 'Document'
                        or request['url'] == 'about:blank'):
                    session.send('Fetch.continueRequest', params)
                    return
                if 'responseStatusCode' in event or 'responseErrorReason' in event:
                    if event.get('responseStatusCode') == 200 and accepting:
                        session.send('Fetch.continueRequest', params)
                        return
                else:
                    data = request.get('postData', '')
                    headers = {key.lower(): value for key, value in request['headers'].items()}
                    if (accepting and not sent and time.monotonic() < self._deadline
                            and request['method'] == 'POST' and request['url'] == url
                            and headers.get('content-type', '').split(';', 1)[0]
                            == 'application/x-www-form-urlencoded'
                            and len(data) <= 1024
                            and parse_qs(data, keep_blank_values=True) == expected_fields):
                        sent = True
                        session.send('Fetch.continueRequest', dict(params, interceptResponse=True))
                        return
                rejected = True
                session.send('Fetch.failRequest', dict(params, errorReason='Aborted'))

            # Intercept the Chromium response as well as the request. A route
            # callback only sees the first URL and cannot prevent a redirect.
            session.on('Fetch.requestPaused', continue_submission)
            self._pace_dispatch('document')
            session.send('Fetch.enable', {'patterns': [{'urlPattern': '*'}]})
            self._submitted_periods.add(period)
            timeout = min(30_000, self.remaining_ms())
            with frame.expect_navigation(wait_until='domcontentloaded', timeout=timeout) as navigation:
                if frame.url != frame_url:
                    raise CollectionError('adapter statement frame changed before submission')
                accepting = True
                form_control.select_option(value=period, timeout=timeout)
            response = navigation.value
            if (rejected or not sent or response is None or response.status != 200
                    or response.url != url or response.request.redirected_from is not None
                    or response.request.method != 'POST'):
                raise CollectionError('adapter statement response is not proven')
            body = response.body()
            self.remaining_ms()
            if not body or len(body) > _MAX_BODY:
                raise CollectionError('adapter statement response is invalid')
            complete = True
            return body
        finally:
            action_started, accepting = accepting, False
            try:
                if action_started and not complete and not frame.is_detached():
                    try:
                        # Keep interception active until the old document and
                        # its timers are gone. The runner may pause on this page.
                        frame.goto('about:blank', wait_until='commit', timeout=1000)
                    except RunInterrupted:
                        raise
                    except Exception:
                        self._page.close()
            finally:
                if not self._page.is_closed():
                    session.detach()

    def save_original(self, url, filename):
        self._save_original(url, filename)

    def save_statement(self, url, filename):
        if self._statement_periods is None:
            raise CollectionError('adapter statement inventory was not offered')
        self._save_original(url, filename, identity=STATEMENT_IDENTITY)

    def _save_original(self, url, filename, **kwargs):
        if self._saved >= self._offered:
            raise CollectionError('adapter original exceeds offered item count')
        if (not isinstance(filename, str) or not filename.endswith('.pdf')
                or Path(filename).name != filename or '\\' in filename):
            raise CollectionError('adapter original filename is invalid')
        body = self.read(url, pdf=True)
        self._saved += 1
        self._save(Original(body, url, filename), **kwargs)
        self.remaining_ms()


def collect(ctx, spec, options, save_download):
    """Execute the frozen trusted catalog candidate once; redact its failures."""
    try:
        if spec is None:
            raise CollectionError('adapter was not prepared before resources')
        api = Acquisition(ctx, spec, options, save_download)
        namespace = {'__name__': 'billcollector_bourse_direct_adapter'}
        # Fixed operator-installed application code; never a YAML-selected path.
        code = compile(spec.source, '<bourse_direct_adapter>', 'exec')
        exec(code, namespace)  # nosec B102
        namespace['collect'](api, copy.deepcopy(options))
        api.remaining_ms()
        if options.get('collect_statements', False) and api._statement_periods is None:
            raise CollectionError('adapter did not prove the monthly statement inventory')
    except RunInterrupted:
        raise
    except Exception:
        raise CollectionError('adapter acquisition failed; inspect before resuming') from None
