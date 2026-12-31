import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "scorecard_spider", ROOT / ".private/scorecard/spider.py")
spider = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(spider)

CATEGORIES = [
    "End-user UX",
    "Onboarding new users",
    "Provider coverage",
    "Reliability",
    "Security & hardening",
    "Recipe contributor UX",
    "Foundation",
    "Safety & non-interference",
]


def snapshot(label, date, score):
    rows = [
        f"| {category} | {score} | — | evidence | plan | **lead** |"
        for category in CATEGORIES
    ]
    return (
        f"## Scores — {label} ({date})\n\n"
        "| Value category | Score | Δ | Evidence | Responsible plan | Position |\n"
        "|---|---|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n"
    )


def test_default_sources_include_live_and_historical_snapshots():
    assert [path.name for path in spider.default_sources()] == [
        "value-scorecard.md",
        "value-scorecard-history.md",
    ]


def test_load_snapshots_combines_sources_in_chronological_order(tmp_path):
    current = tmp_path / "value-scorecard.md"
    history = tmp_path / "value-scorecard-history.md"
    current.write_text(snapshot("current", "2026-12-31", 80), encoding="utf-8")
    history.write_text(
        snapshot("older", "2026-12-30", 70)
        + "\n"
        + snapshot("oldest", "2026-12-29", 60),
        encoding="utf-8",
    )

    snapshots = spider.load_snapshots([current, history])

    assert [item.label for item in snapshots] == ["oldest", "older", "current"]
    assert [item.values["Reliability"] for item in snapshots] == [60, 70, 80]
    assert len(spider.load_snapshots([current])) == 1
