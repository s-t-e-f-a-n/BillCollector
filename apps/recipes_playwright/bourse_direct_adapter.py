"""Bourse Direct original notice and statement adapter for the engine boundary."""

import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

SUPPORTS_STATEMENTS = True

CHAINS = {
    "page_url": [{"method": "url"}],
    "open_calendar": [
        {"method": "locator", "arguments": [{"selector": "a[href='/fr/page/avis-operes']:visible"}]},
        {"method": "first"}, {"method": "click"},
    ],
    "calendar": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='avis-operes.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "body"}]},
        {"method": "inner_html"},
    ],
    "select_account": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='avis-operes.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "select#nc"}]},
        {"method": "select_option", "arguments": [{"value": "synthetic"}]},
    ],
    "submit_account": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='avis-operes.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "select#nc"}]},
        {"method": "evaluate", "arguments": [{"expression": "select => { const f = select.form; if (!f || f.method.toLowerCase() !== 'get' || new URL(f.action).origin !== location.origin || new URL(f.action).pathname !== location.pathname) throw Error('ACCOUNT_FORM_REFUSED'); f.requestSubmit(); }"}]},
    ],
    "previous_month": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='avis-operes.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "a[title='Mois précédent']"}]},
        {"method": "click"},
    ],
    "pause": [{"method": "wait_for_timeout", "arguments": [{"timeout": 25}]}],
    "ready": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='avis-operes.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "select#nc"}]},
        {"method": "wait_for", "arguments": [{"state": "attached"}]},
    ],
    "open_statements": [
        {"method": "locator", "arguments": [{"selector": "a[href='/fr/page/releves']:visible"}]},
        {"method": "first"}, {"method": "click"},
    ],
    "statement_view": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='releves.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "form#frmRlv"}]},
        {"method": "evaluate", "arguments": [{"expression": """form => ({
            html: form.ownerDocument.body.innerHTML, url: form.ownerDocument.URL,
            method: form.method, action: form.action,
            fields: Array.from(new FormData(form).entries()),
            selectors: form.querySelectorAll('select[name="RlvCombo"]').length,
            periods: Array.from(form.querySelectorAll('select[name="RlvCombo"] option'),
                option => ({value: option.value, text: option.text, selected: option.selected,
                            disabled: option.disabled}))
        })"""}]},
    ],
    "select_statement_account": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='releves.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "form#frmCompte select#nc"}]},
        {"method": "select_option", "arguments": [{"value": "synthetic"}]},
    ],
    "submit_statement_account": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='releves.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "form#frmCompte select#nc"}]},
        {"method": "evaluate", "arguments": [{"expression": """select => {
            const form = select.form;
            const target = new URL(form.action);
            if (form.method.toLowerCase() !== 'get' || target.origin !== location.origin ||
                target.pathname !== '/priv/new/releves.php' || target.hash ||
                Array.from(new FormData(form).keys()).join() !== 'nc') {
                throw Error('STATEMENT_ACCOUNT_FORM_REFUSED');
            }
            form.requestSubmit();
        }"""}]},
    ],
    "statement_period": [
        {"method": "frame_locator", "arguments": [{"selector": "iframe[src*='releves.php']"}]},
        {"method": "locator", "arguments": [{"selector_or_locator": "form#frmRlv select[name='RlvCombo']"}]},
        {"method": "select_option", "arguments": [{"value": "synthetic"}]},
    ],
}

_NOTICE = "/priv/new/releveOpe.php"
_EMPTY = "Vous n'avez pas effectué d'opération ce mois-ci."
_STATEMENTS = "/priv/new/releves.php"
_STATEMENT = "/priv/new/releveCompte.php"
_MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin",
           "juillet", "août", "septembre", "octobre", "novembre", "décembre")


class _Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.accounts, self.links, self.text = [], [], []
        self._select = False
        self._option = None
        self._anchor = None
        self.select_count = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "select":
            self._select = values.get("id") == "nc"
            self.select_count += int(self._select)
        elif tag == "option" and self._select:
            self._option = {"value": values.get("value"), "selected": "selected" in values, "text": ""}
            self.accounts.append(self._option)
        elif tag == "a":
            self._anchor = dict(values, text="")
            self.links.append(self._anchor)

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = False
        elif tag == "option":
            self._option = None
        elif tag == "a":
            self._anchor = None

    def handle_data(self, data):
        self.text.append(data)
        if self._option is not None:
            self._option["text"] += data
        if self._anchor is not None:
            self._anchor["text"] += data


def _account(document, kind):
    pattern = re.compile(r"\(Compte\s+" + re.escape(kind) + r"\)\s*$", re.IGNORECASE)
    found = [item for item in document.accounts if pattern.search(" ".join(item["text"].split()))]
    if (document.select_count != 1 or len(found) != 1 or not found[0]["value"]
            or not found[0]["value"].isdigit()
            or len({item["value"] for item in document.accounts}) != len(document.accounts)):
        raise ValueError("account identity is ambiguous")
    return found[0]


def _target(value, account, period, *, pdf=False, base):
    parts = urlsplit(value)
    if ((parts.scheme, parts.netloc) != (urlsplit(base).scheme, urlsplit(base).netloc)
            or parts.path != _NOTICE or parts.fragment or parts.username or parts.password):
        raise ValueError("notice source path is not proven")
    query = parse_qs(parts.query, keep_blank_values=True)
    expected = {"nc", "type", "year", "month", "day", "trash"} | ({"pdf"} if pdf else set())
    if set(query) != expected or any(len(items) != 1 or not items[0] for items in query.values()):
        raise ValueError("notice identity is incomplete")
    if query["nc"][0] != account or query["type"][0] != "RO" or query["trash"][0] != "/avis.pdf":
        raise ValueError("notice identity changed")
    if pdf and query["pdf"] != ["1"]:
        raise ValueError("original link is not a PDF")
    observed = (int(query["year"][0]), int(query["month"][0]))
    if observed != period:
        raise ValueError("notice month changed")
    day = date(int(query["year"][0]), int(query["month"][0]), int(query["day"][0]))
    return value, day


def _calendar(document, account, period, base):
    selected = [item for item in document.accounts if item["selected"]]
    if (len(selected) != 1 or selected[0]["value"] != account or document.select_count != 1):
        raise ValueError("selected account changed")
    previous = [re.fullmatch(r"javascript:MoisPrecedent\('RO',([0-9]+),([0-9]+),([0-9]+)\)", item.get("href", ""))
                for item in document.links]
    previous = [item for item in previous if item]
    if len(previous) != 1 or previous[0][1] != account or (int(previous[0][3]), int(previous[0][2])) != period:
        raise ValueError("calendar month is not proven")
    offered = []
    for item in document.links:
        match = re.fullmatch(r"(?:javascript:)?ouvrePopup\('([^']+)'(?:,[^)]*)?\);?", item.get("href", ""))
        if "linkE" in item.get("class", "").split():
            if not match:
                raise ValueError("offered notice control changed")
            offered.append(_target(urljoin(base, match[1]), account, period, base=base))
    if not offered and _EMPTY not in "".join(document.text):
        raise ValueError("empty month is not proven")
    if len({day for _, day in offered}) != len(offered):
        raise ValueError("offered notice identity is ambiguous")
    return offered


def _statement_path(value, path, base):
    parts = urlsplit(value)
    if ((parts.scheme, parts.netloc) != (urlsplit(base).scheme, urlsplit(base).netloc)
            or parts.path != path or parts.fragment or parts.username is not None
            or parts.password is not None):
        raise ValueError("statement path is not proven")
    return parts


def _period(text):
    match = re.fullmatch(r"([^ ]+) ([0-9]{4})", " ".join(text.split()).casefold())
    if not match or match[1] not in _MONTHS or int(match[2]) < 1:
        raise ValueError("offered statement period is invalid")
    return int(match[2]), _MONTHS.index(match[1]) + 1


def _statement_account(view, kind, notice_account, base):
    _statement_path(view["url"], _STATEMENTS, base)
    document = _Document(view["html"])
    account = _account(document, kind)
    if " ".join(account["text"].split()) != " ".join(notice_account["text"].split()):
        raise ValueError("statement account mapping is not proven")
    return document, account


def _statement_inventory(view, kind, notice_account, value, base):
    document, account = _statement_account(view, kind, notice_account, base)
    if (account["value"] != value or not account["selected"]
            or sum(item["selected"] for item in document.accounts) != 1):
        raise ValueError("selected statement account changed")

    action = _statement_path(view["action"], _STATEMENTS, base)
    if view["method"].lower() != "post" or action.query or view["selectors"] != 1:
        raise ValueError("statement period form is not proven")
    periods = view["periods"]
    if (not 1 <= len(periods) <= 120
            or any(item["disabled"] or not re.fullmatch(r"[0-9]+", item["value"]) for item in periods)):
        raise ValueError("offered statement list is invalid")
    offered = [(_period(item["text"]), item["value"]) for item in periods]
    selected = [item["value"] for item in periods if item["selected"]]
    if (len({month for month, _ in offered}) != len(offered)
            or len({position for _, position in offered}) != len(offered)
            or len(selected) != 1
            or sorted(view["fields"]) != sorted([["nc", value], ["RlvCombo", selected[0]]])):
        raise ValueError("offered statement period is ambiguous")
    return document, offered, selected[0]


def _statement_target(value, account, period, base, *, pdf=False):
    parts = _statement_path(value, _STATEMENT, base)
    query = parse_qs(parts.query, keep_blank_values=True)
    fixed = {"nc": [account], "type": ["RE"]}
    if pdf:
        fixed.update(trash=["/avis.pdf"], pdf=["1"])
    found = query.pop("dt", [])
    if query != fixed or len(found) != 1 or not re.fullmatch(r"[0-9]{8}", found[0]):
        raise ValueError("statement source identity is not proven")
    raw = found[0]
    day = date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
    if (day.year, day.month) != period:
        raise ValueError("offered statement period changed")
    return day


def _collect_statements(api, kind, notice_account, base):
    api.call("open_statements")
    view = api.call("statement_view")
    _, chosen = _statement_account(view, kind, notice_account, base)
    account = chosen["value"]
    if not chosen["selected"]:
        api.call("select_statement_account", value=account)
        api.call("submit_statement_account", paced=True)
        transition_deadline = api.remaining_ms() - 5000
        while True:
            view = api.call("statement_view")
            _, observed = _statement_account(view, kind, notice_account, base)
            if observed["selected"] and observed["value"] == account:
                break
            if api.remaining_ms() <= transition_deadline:
                raise ValueError("statement account transition did not finish")
            api.call("pause")

    document, offered, active = _statement_inventory(view, kind, notice_account, account, base)
    today = api.dates.today
    if any(month > (today.year, today.month) for month, _ in offered):
        raise ValueError("offered statement period is in the future")
    api.offered(len(offered), statements=True)
    for month, position in offered:
        if active != position:
            body = api.submit_statement_period("statement_period", view["action"],
                                               account=account, period=position)
            view = api.call("statement_view")
            _, current, active = _statement_inventory(view, kind, notice_account, account, base)
            if current != offered or active != position:
                raise ValueError("offered statement selection changed")
            document = _Document(body.decode("utf-8", "replace"))

        popups = [item["href"] for item in document.links if "releveCompte.php" in item.get("href", "")]
        match = re.fullmatch(r"javascript:ouvrePopup\('([^']+)','encours'\);?", popups[0]) if len(popups) == 1 else None
        if match is None:
            raise ValueError("offered statement link is not unique")
        target = urljoin(view["url"], match[1])
        day = _statement_target(target, account, month, base)
        if day > today:
            raise ValueError("offered statement date is in the future")
        original_page = _Document(api.read(target, paced=True).decode("utf-8", "replace"))
        links = [item["href"] for item in original_page.links
                 if item.get("href") and item["text"].strip() == "Format PDF"]
        if len(links) != 1:
            raise ValueError("statement PDF link is not unique")
        pdf_url = urljoin(target, links[0])
        if _statement_target(pdf_url, account, month, base, pdf=True) != day:
            raise ValueError("statement original date changed")
        api.save_statement(pdf_url, f"BourseDirect_Statement_{kind}_{day:%Y-%m}_{day.isoformat()}.pdf")


def collect(api, options):
    """Collect complete intersecting months; native history handles revisions."""
    api.call("open_calendar")
    entry = api.call("page_url")
    base = urljoin(entry, "/priv/new/avis-operes.php")
    api.call("ready")
    document = _Document(api.call("calendar"))
    selected = _account(document, options["account_type"])
    if not selected["selected"]:
        api.call("select_account", value=selected["value"])
        api.call("submit_account")
        api.call("ready")
    account = selected["value"]
    observed_period = api.months[0]
    for index, period in enumerate(api.months):
        transition_deadline = api.remaining_ms() - 5000
        while True:
            document = _Document(api.call("calendar"))
            if _account(document, options["account_type"])["value"] != account:
                raise ValueError("account changed")
            expected = f"javascript:MoisPrecedent('RO',{account},{period[1]},{period[0]})"
            if any(link.get("href") == expected for link in document.links):
                break
            # While frame navigation commits, only the preceding complete
            # calendar is allowed. A different rendered month is source drift.
            if index == 0:
                raise ValueError("initial calendar month changed")
            _calendar(document, account, observed_period, base)
            if api.remaining_ms() <= transition_deadline:
                raise ValueError("calendar transition did not finish")
            api.call("pause")
        if _account(document, options["account_type"])["value"] != account:
            raise ValueError("account changed")
        offered = _calendar(document, account, period, base)
        api.offered(len(offered))
        for notice_url, day in offered:
            if day > api.dates.today:
                raise ValueError("notice date is in the future")
            notice = _Document(api.read(notice_url).decode("utf-8", "strict"))
            links = [item["href"] for item in notice.links
                     if item.get("href") and item.get("text", "").strip() == "Format PDF"]
            if len(links) != 1:
                raise ValueError("original PDF link is not unique")
            pdf_url, pdf_day = _target(urljoin(notice_url, links[0]), account, period, pdf=True, base=base)
            if pdf_day != day:
                raise ValueError("original PDF date changed")
            api.save_original(pdf_url, f"BourseDirect_{options['account_type']}_{day.isoformat()}.pdf")
        observed_period = period
        if index + 1 < len(api.months):
            api.call("previous_month")
    if options.get("collect_statements", False):
        _collect_statements(api, options["account_type"], selected, base)
