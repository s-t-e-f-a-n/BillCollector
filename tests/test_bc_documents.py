"""Offline contract tests for declarative document collection."""

from datetime import date, timedelta
import hashlib
from types import SimpleNamespace

import pytest

from billcollector import collection, documents as document_engine
from billcollector.collection import CollectionError
from billcollector.documents import (
    LOCALES,
    CandidatesBelowMinimum,
    DateParseError,
    build_order_pattern,
    candidate_key,
    collect_documents,
    compare_order_pattern,
    parse_date,
    resolve_locale,
    select_candidates,
    validate_options,
)


EXPECTED_LOCALES = frozenset({
    "en", "bg", "hr", "cs", "da", "de", "et", "el", "es", "fi",
    "fr", "ga", "hu", "it", "lv", "lt", "mt", "nl", "pl", "pt",
    "ro", "sk", "sl", "sv", "no", "ru", "uk", "tr", "ar", "he",
    "hi",
})

MONTH_FIXTURES = [
    ("en", "March", "Mar"),
    ("bg", "март", "март"),
    ("hr", "ožujka", "ožu"),
    ("cs", "března", "bře"),
    ("da", "marts", "mar."),
    ("de", "März", "März"),
    ("et", "märts", "märts"),
    ("el", "Μαρτίου", "Μαρ"),
    ("es", "marzo", "mar"),
    ("fi", "maaliskuuta", "maalisk."),
    ("fr", "mars", "mars"),
    ("ga", "Márta", "Márta"),
    ("hu", "március", "márc."),
    ("it", "marzo", "mar"),
    ("lv", "marts", "marts"),
    ("lt", "kovo", "kov."),
    ("mt", "Marzu", "Mar"),
    ("nl", "maart", "mrt."),
    ("pl", "marca", "mar"),
    ("pt", "março", "mar."),
    ("ro", "martie", "mar."),
    ("sk", "marca", "mar"),
    ("sl", "marec", "mar."),
    ("sv", "mars", "mars"),
    ("no", "mars", "mar."),
    ("ru", "марта", "мар."),
    ("uk", "березня", "бер."),
    ("tr", "Mart", "Mar"),
    ("ar", "مارس", "مارس"),
    ("he", "מרץ", "מרץ"),
    ("hi", "मार्च", "मार्च"),
]


def make_options(**overrides):
    options = {
        "documents": {
            "container": "tr.invoice",
            "fields": {
                "date": {"selector": "td.date", "format": "%Y-%m-%d"},
                "id": "td.identifier",
                "link": "a.download",
            },
        },
        "intent": {
            "strategy": "all_unseen",
            "sort_by": "date",
            "limit": 20,
            "verify": {"min_candidates": 1, "require_date_parse": True},
        },
        "max_items": 200,
        "timeout_ms": 1000,
        "event_window_ms": 10,
    }
    for key, value in overrides.items():
        if key == "intent":
            options["intent"].update(value)
        elif key == "fields":
            options["documents"]["fields"].update(value)
        else:
            options[key] = value
    return options


def make_row(text, identifier=None, link=None, *, visible=True, label=None,
             dom_index=0):
    return {
        "date": text,
        "id": identifier,
        "link": link if link is not None else f"download-{identifier or text}",
        "visible": visible,
        "label": label if label is not None else identifier or text,
        "dom_index": dom_index,
    }


def parsed_row(day, identifier, *, link=None, dom_index=0, label=None):
    return {
        "date": day,
        "id": identifier,
        "link": link or f"download-{identifier}",
        "label": label or identifier,
        "visible": True,
        "dom_index": dom_index,
    }


def select(rows, **overrides):
    arguments = {
        "strategy": "all_unseen",
        "latest_n": None,
        "limit": 20,
        "max_age_days": None,
        "min_candidates": 1,
        "require_date_parse": True,
        "known_keys": frozenset(),
    }
    arguments.update(overrides)
    return select_candidates(rows, **arguments)


def test_locale_registry_and_language_subtag_resolution():
    assert LOCALES == EXPECTED_LOCALES
    assert len(LOCALES) == 31
    assert resolve_locale("de_DE") == "de"
    assert resolve_locale("FR-ca") == "fr"
    assert resolve_locale("EN") == "en"
    for tag in ("", "xx", "ja", None, 4):
        with pytest.raises(ValueError):
            resolve_locale(tag)


@pytest.mark.parametrize("locale,full,abbreviated", MONTH_FIXTURES)
def test_every_builtin_locale_parses_full_and_abbreviated_months(
        locale, full, abbreviated):
    assert parse_date(f"15 {full} 2027", "%d %B %Y", locale) == date(2027, 3, 15)
    assert parse_date(f"15 {abbreviated} 2027", "%d %b %Y", locale) == date(2027, 3, 15)


def test_locale_matching_is_case_accent_and_nfkc_insensitive():
    assert parse_date("15 MARZ 2027", "%d %B %Y", "de_DE") == date(2027, 3, 15)
    assert parse_date("１５ Ｍäｒｚ ２０２７", "%d %B %Y", "de") == date(2027, 3, 15)
    assert parse_date("15 كانون الثاني 2027", "%d %B %Y", "ar") == date(2027, 1, 15)
    assert parse_date("15 يناير 2027", "%d %B %Y", "ar") == date(2027, 1, 15)


def test_cjk_explicit_format_literals_need_no_locale_table():
    assert parse_date("2027年4月15日", "%Y年%m月%d日") == date(2027, 4, 15)


def test_explicit_formats_are_strict_and_support_shared_shorthands():
    assert parse_date("15/04/2027", "DD/MM/YYYY") == date(2027, 4, 15)
    assert parse_date("15.04.2027", "DD.MM.YYYY") == date(2027, 4, 15)
    assert parse_date("04/15/2027", "%m/%d/%Y") == date(2027, 4, 15)
    for text, fmt in (
        ("3/04/2027", "%d/%m/%Y"),
        ("15/04/2027 ", "%d/%m/%Y"),
        ("31/02/2027", "%d/%m/%Y"),
        ("2027-04-15", "%d/%m/%Y"),
        ("15/04/2027", "%Y-%m-%d"),
    ):
        with pytest.raises(DateParseError) as caught:
            parse_date(text, fmt)
        assert "date_parse_failed" in str(caught.value)
        assert text not in str(caught.value)


def test_no_format_accepts_only_strict_iso_or_unambiguous_numeric_dates():
    assert parse_date("2027-04-15") == date(2027, 4, 15)
    assert parse_date("15/04/2027") == date(2027, 4, 15)
    assert parse_date("04/15/2027") == date(2027, 4, 15)
    assert parse_date("15.04.2027") == date(2027, 4, 15)
    assert parse_date("04-15-2027") == date(2027, 4, 15)
    assert parse_date("15/04/27") == date(2027, 4, 15)
    assert parse_date("15/04/68") == date(2068, 4, 15)
    assert parse_date("15/04/69") == date(1969, 4, 15)
    for text in ("2027-4-15", "03/04/2027", "99/99/2027", "2027-02-30", "15/04/2027 "):
        with pytest.raises(DateParseError):
            parse_date(text)


def test_nfkc_and_arabic_indic_digits_are_normalized_before_parsing():
    assert parse_date("１５.０４.２０２７") == date(2027, 4, 15)
    assert parse_date("١٥/٠٤/٢٠٢٧") == date(2027, 4, 15)
    assert parse_date("１５/０４/２０２７", "%d/%m/%Y") == date(2027, 4, 15)


def test_parse_errors_are_sanitized_and_carry_row_context():
    secret = "raw-customer-cell-must-not-leak"
    with pytest.raises(DateParseError) as caught:
        parse_date(secret)
    assert caught.value.row_index == -1
    assert secret not in str(caught.value)
    rows = [make_row("2027-01-01", "new", dom_index=0),
            make_row(secret, "old", dom_index=1)]
    with pytest.raises(DateParseError) as caught:
        select(rows)
    assert caught.value.row_index == 1
    assert secret not in str(caught.value)


def test_candidate_key_uses_normalized_id_or_date_link_sha256():
    parsed = date(2027, 4, 15)
    assert candidate_key("  INV\n 42  ", parsed, "ignored") == "INV 42"
    expected = hashlib.sha256(b"2027-04-15Download PDF").hexdigest()
    assert candidate_key(None, parsed, " Download   PDF ") == expected
    assert candidate_key("  ", parsed, "Download PDF") == hashlib.sha256(
        b"2027-04-15Download PDF").hexdigest()


def test_candidate_guard_counts_visible_rows_before_parse_filtering():
    with pytest.raises(CandidatesBelowMinimum) as caught:
        select([], min_candidates=1)
    assert (caught.value.observed, caught.value.minimum) == (0, 1)
    assert "0" in str(caught.value) and "1" in str(caught.value)
    assert select([], min_candidates=0) == []
    rows = [make_row("bad", "bad", visible=True),
            make_row("2027-01-01", "hidden", visible=False)]
    assert select(rows, min_candidates=1, require_date_parse=False) == []
    with pytest.raises(CandidatesBelowMinimum):
        select(rows, min_candidates=2, require_date_parse=False)


def test_selection_read_bound_counts_only_visible_rows():
    rows = [
        make_row("not-a-date", str(index), visible=False, dom_index=index)
        for index in range(200)
    ]
    rows.append(make_row("2027-01-01", "visible", dom_index=200))
    assert [row["id"] for row in select(rows)] == ["visible"]
    visible_rows = [
        make_row("2027-01-01", str(index), dom_index=index)
        for index in range(201)
    ]
    with pytest.raises(CollectionError, match="200"):
        select(visible_rows)


def test_require_date_parse_false_excludes_bad_rows_and_true_checks_full_column():
    rows = [make_row("2027-03-01", "new", dom_index=0),
            make_row("not-a-date", "bad-old", dom_index=1),
            make_row("2027-01-01", "old", dom_index=2)]
    assert [row["id"] for row in select(rows, require_date_parse=False)] == ["new", "old"]
    with pytest.raises(DateParseError) as caught:
        select(rows, strategy="newest_only")
    assert caught.value.row_index == 1


def test_parse_sort_dedupe_is_deterministic_for_shuffled_dom_and_ties():
    rows = [
        parsed_row(date(2027, 1, 1), "old", dom_index=0),
        parsed_row(date(2027, 3, 1), "new", dom_index=1),
        parsed_row(date(2027, 2, 1), "middle", dom_index=2),
        parsed_row(date(2027, 3, 1), "new-tie", dom_index=3),
    ]
    selected = select(rows)
    assert [row["id"] for row in selected] == ["new", "new-tie", "middle", "old"]
    shuffled = [rows[2], rows[0], rows[3], rows[1]]
    assert [row["id"] for row in select(shuffled)] == ["new-tie", "new", "middle", "old"]


def test_all_three_strategies_dedupe_and_apply_limits():
    rows = [
        parsed_row(date(2027, 1, 1), "old"),
        parsed_row(date(2027, 3, 1), "new"),
        parsed_row(date(2027, 2, 1), "middle"),
    ]
    assert [row["id"] for row in select(rows, strategy="newest_only")] == ["new"]
    known = frozenset({candidate_key("middle", date(2027, 2, 1), "download-middle")})
    assert [row["id"] for row in select(rows, known_keys=known)] == ["new", "old"]
    assert [row["id"] for row in select(
        rows, strategy="latest_n", latest_n=2, known_keys=known,
    )] == ["new"]
    assert [row["id"] for row in select(rows, limit=1)] == ["new"]
    assert select(rows, strategy="newest_only", known_keys=frozenset({
        candidate_key("new", date(2027, 3, 1), "download-new"),
    })) == []


def test_duplicate_keys_within_the_column_are_emitted_once():
    rows = [parsed_row(date(2027, 2, 1), "same", dom_index=0),
            parsed_row(date(2027, 1, 1), "same", dom_index=1)]
    assert len(select(rows)) == 1


def test_max_age_days_filters_only_candidates_older_than_cutoff():
    today = date.today()
    rows = [parsed_row(today, "today"),
            parsed_row(today - timedelta(days=10), "ten"),
            parsed_row(today - timedelta(days=31), "old")]
    assert [row["id"] for row in select(rows, max_age_days=30)] == ["today", "ten"]


def test_order_pattern_builds_direction_anomalies_and_window():
    clean = build_order_pattern([
        {"date": date(2026, 12, 1), "label": " December "},
        {"date": date(2026, 11, 1), "label": "November"},
        {"date": date(2026, 10, 1), "label": "October"},
    ])
    assert clean == {
        "direction": "desc",
        "anomalies": [],
        "window": ["2026-10-01", "2026-12-01"],
    }
    ascending = build_order_pattern([
        {"date": date(2026, 10, 1), "label": "October"},
        {"date": date(2026, 11, 1), "label": "November"},
        {"date": date(2026, 12, 1), "label": "December"},
    ])
    assert ascending["direction"] == "asc"
    assert build_order_pattern([])["window"] is None


def test_order_comparison_detects_flip_anomaly_delta_and_old_window_only():
    stored = {
        "direction": "desc",
        "anomalies": ["Notice"],
        "window": ["2026-10-01", "2026-12-01"],
    }
    assert compare_order_pattern(stored, stored) == []
    flipped = {**stored, "direction": "asc"}
    assert compare_order_pattern(stored, flipped) == ["direction_flip"]
    changed = {**stored, "anomalies": ["Notice", "Notice"]}
    assert compare_order_pattern(stored, changed) == ["anomaly_delta"]
    older = {**stored, "window": ["2026-09-01", "2026-12-01"]}
    assert compare_order_pattern(stored, older) == ["out_of_window"]
    newer = {**stored, "window": ["2026-10-01", "2027-01-01"]}
    assert compare_order_pattern(stored, newer) == []
    assert compare_order_pattern({**stored, "direction": "mixed"}, flipped) == []


def test_order_comparison_treats_malformed_patterns_as_neutral():
    stored = {
        "direction": "desc",
        "anomalies": ["Notice"],
        "window": ["2026-10-01", "2026-12-01"],
    }
    malformed_stored = {**stored, "anomalies": None}
    malformed_observed = {**stored, "window": ["not-a-date", "2026-12-01"]}
    assert compare_order_pattern(malformed_stored, stored) == []
    assert compare_order_pattern(stored, malformed_observed) == []


def test_pinned_grouped_and_reversed_tables_are_order_warnings_not_parse_errors():
    stored = build_order_pattern([
        {"date": date(2026, 12, 1), "label": "A"},
        {"date": date(2026, 11, 1), "label": "B"},
        {"date": date(2026, 10, 1), "label": "C"},
        {"date": date(2026, 9, 1), "label": "D"},
    ])
    variants = [
        [
            {"date": date(2026, 1, 1), "label": "Pinned notice"},
            {"date": date(2026, 12, 1), "label": "A"},
            {"date": date(2026, 11, 1), "label": "B"},
            {"date": date(2026, 10, 1), "label": "C"},
            {"date": date(2026, 9, 1), "label": "D"},
        ],
        [
            {"date": date(2026, 12, 1), "label": "A"},
            {"date": date(2026, 10, 1), "label": "C"},
            {"date": date(2026, 11, 1), "label": "B"},
            {"date": date(2026, 9, 1), "label": "D"},
        ],
        list(reversed([
            {"date": date(2026, 12, 1), "label": "A"},
            {"date": date(2026, 11, 1), "label": "B"},
            {"date": date(2026, 10, 1), "label": "C"},
            {"date": date(2026, 9, 1), "label": "D"},
        ])),
    ]
    for rows in variants:
        observed = build_order_pattern(rows)
        assert compare_order_pattern(stored, observed)


def test_validate_options_accepts_defaults_and_shorthand():
    options = make_options()
    del options["max_items"]
    del options["timeout_ms"]
    del options["event_window_ms"]
    options["documents"]["fields"]["date"]["format"] = "YYYY-MM-DD"
    validate_options(options)
    options["intent"] = {"strategy": "newest_only", "sort_by": "date"}
    validate_options(options)


@pytest.mark.parametrize("mutate,message", [
    (lambda o: o.update({"unknown": 1}), "unknown"),
    (lambda o: o["documents"].update({"container": " "}), "container"),
    (lambda o: o["documents"]["fields"].update({"link": ""}), "link"),
    (lambda o: o["documents"]["fields"].update({"date": {"format": "%Y"}}), "selector"),
    (lambda o: o["documents"]["fields"]["date"].update({"locale": "xx"}), "locale"),
    (lambda o: o["documents"]["fields"]["date"].update({"format": "%Q"}), "format"),
    (lambda o: o["intent"].update({"strategy": "sometimes"}), "strategy"),
    (lambda o: o["intent"].update({"sort_by": "id"}), "sort_by"),
    (lambda o: o["intent"].update({"strategy": "latest_n"}), "latest_n"),
    (lambda o: o["intent"].update({"latest_n": 2}), "latest_n"),
    (lambda o: o["intent"].update({"strategy": "latest_n", "latest_n": 0}), "latest_n"),
    (lambda o: o["intent"].update({"limit": 0}), "limit"),
    (lambda o: o["intent"].update({"limit": 101}), "limit"),
    (lambda o: o["intent"].update({"max_age_days": 0}), "max_age_days"),
    (lambda o: o["intent"].update({"verify": {"min_candidates": -1}}), "min_candidates"),
    (lambda o: o["intent"].update({"verify": {"require_date_parse": "yes"}}), "require_date_parse"),
    (lambda o: o.update({"max_items": 201}), "max_items"),
    (lambda o: o.update({"timeout_ms": 10, "event_window_ms": 10}), "event_window_ms"),
])
def test_validate_options_rejects_invalid_shapes_and_bounds(mutate, message):
    options = make_options()
    mutate(options)
    with pytest.raises(CollectionError, match=message):
        validate_options(options)


class FakeTarget:
    def __init__(self, row):
        self.row = row
        self.disposed = False

    def dispose(self):
        self.disposed = True

    def evaluate(self, _script):
        return {"text": self.row["link"], "href": self.row.get("href")}


class FakeAnchorLocator:
    def __init__(self, row):
        self.row = row

    def count(self):
        return 1

    def element_handle(self, **_kwargs):
        return FakeTarget(self.row)


class FakeRowLocator:
    def __init__(self, row):
        self.row = row

    def locator(self, selector):
        assert selector == "a.download"
        return FakeAnchorLocator(self.row)


class FakeRowsLocator:
    def __init__(self, page):
        self.page = page

    def nth(self, index):
        return FakeRowLocator(self.page.rows[index])


class FakePage:
    def __init__(self, rows):
        self.rows = rows
        self.url = "https://fixture.invalid/list"
        self.evaluate_calls = []

    def evaluate(self, script, argument=None):
        self.evaluate_calls.append((script, argument))
        if isinstance(argument, list):
            return None
        return [dict(row) for row in self.rows]

    def locator(self, selector):
        assert selector == "tr.invoice"
        return FakeRowsLocator(self)


def test_collect_reads_full_column_then_downloads_sorted_direct_anchors(monkeypatch):
    rows = [
        make_row("2027-01-01", "old", "old-link", dom_index=0),
        make_row("2027-03-01", "new", "new-link", dom_index=1),
        make_row("2027-02-01", "middle", "middle-link", dom_index=2),
    ]
    page = FakePage(rows)
    clicked = []
    saved = []
    evidence = []

    def download_one(_page, _context, target, save, index, count, deadline, event,
                     **_kwargs):
        clicked.append(target.row["id"])
        return save(SimpleNamespace(row=target.row))

    monkeypatch.setattr(collection, "_download_one", download_one)

    def save(download, *, source_key):
        saved.append((download.row["id"], source_key))
        return download.row["id"]

    result = collect_documents(
        page, object(), save, make_options(), frozenset(),
        evidence_callback=evidence.append,
    )
    assert result == ["new", "middle", "old"]
    assert clicked == ["new", "middle", "old"]
    assert [key for _, key in saved] == [
        collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, key)
        for key in ("new", "middle", "old")
    ]
    assert evidence[0]["date_order"]["direction"] == "mixed"
    assert evidence[0]["date_order"]["window"] == ["2027-01-01", "2027-03-01"]


def test_collect_emits_single_row_order_observation_without_download(monkeypatch):
    row = make_row("2027-02-01", "only", "only-link", dom_index=0)
    page = FakePage([row])
    evidence = []
    known = frozenset({
        candidate_key("only", date(2027, 2, 1), "only-link"),
    })
    monkeypatch.setattr(
        collection, "_download_one",
        lambda *args, **kwargs: pytest.fail("known row must not download"),
    )

    result = collect_documents(
        page, object(), lambda *args, **kwargs: None, make_options(), known,
        evidence_callback=evidence.append,
    )

    assert result == []
    assert evidence == [{"date_order": {
        "direction": "mixed",
        "anomalies": [],
        "window": ["2027-02-01", "2027-02-01"],
    }}]


def test_collect_preflight_failures_never_click_and_empty_guard_can_be_disabled(monkeypatch):
    page = FakePage([make_row("2027-02-01", "new"), make_row("bad-secret", "old")])
    monkeypatch.setattr(collection, "_download_one", lambda *args, **kwargs: pytest.fail("clicked"))
    with pytest.raises(DateParseError) as caught:
        collect_documents(page, object(), lambda *args, **kwargs: None,
                          make_options(), frozenset())
    assert "bad-secret" not in str(caught.value)
    empty = FakePage([])
    with pytest.raises(CandidatesBelowMinimum):
        collect_documents(empty, object(), lambda *args, **kwargs: None,
                          make_options(), frozenset())
    options = make_options(intent={"verify": {"min_candidates": 0}})
    assert collect_documents(empty, object(), lambda *args, **kwargs: None,
                             options, frozenset()) == []


def test_collect_enforces_read_bound_before_any_download(monkeypatch):
    rows = [make_row("2027-01-01", str(index), dom_index=index) for index in range(201)]
    page = FakePage(rows)
    monkeypatch.setattr(collection, "_download_one", lambda *args, **kwargs: pytest.fail("clicked"))
    with pytest.raises(CollectionError, match="200"):
        collect_documents(page, object(), lambda *args, **kwargs: None,
                          make_options(), frozenset())


def test_collect_read_bound_ignores_hidden_rows(monkeypatch):
    rows = [
        make_row("not-a-date", str(index), visible=False, dom_index=index)
        for index in range(200)
    ]
    rows.append(make_row("2027-01-01", "visible", dom_index=200))
    known = frozenset({
        candidate_key("visible", date(2027, 1, 1), "download-visible"),
    })
    monkeypatch.setattr(
        collection, "_download_one",
        lambda *args, **kwargs: pytest.fail("known row must not download"),
    )
    assert collect_documents(
        FakePage(rows), object(), lambda *args, **kwargs: None,
        make_options(), known,
    ) == []


def test_browser_read_bound_counts_only_visible_rows():
    from playwright.sync_api import sync_playwright

    def markup(visible):
        rows = []
        for index in range(201):
            style = "" if index in visible else " style=\"display:none\""
            rows.append(
                f"<tr{style}><td class=\"date\">2027-01-01</td>"
                f"<td><a href=\"/d{index}\">Document</a></td></tr>"
            )
        return "<table>" + "".join(rows) + "</table>"

    argument = {
        "container": "tr",
        "max_items": 200,
        "fields": {"date": {"selector": "td.date"}, "id": None, "link": "a"},
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(markup({200}))
            rows = page.evaluate(document_engine._READ_ROWS, argument)
            assert len(rows) == 1
            assert rows[0]["dom_index"] == 200
            assert rows[0]["date"] == "2027-01-01"
            argument["max_items"] = 1
            page.set_content(markup({0, 200}))
            assert page.evaluate(document_engine._READ_ROWS, argument) is None
        finally:
            browser.close()


def test_download_documents_is_registered_as_standalone_collection_action():
    assert "download_documents" in collection.COLLECTION_ACTION_METHODS
    method = {"method": "download_documents", "arguments": [make_options()]}
    collection.validate_collection_chain([method])
    with pytest.raises(CollectionError, match="standalone"):
        collection.validate_collection_chain([
            {"method": "locator", "arguments": [{"selector": "body"}]}, method,
        ])
