"""Tests for DocDB access, the aind_docdb discovery adapter and ``ngw project inspect``."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from neuroglancer_workbench import cli, onboarding
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import docdb
from neuroglancer_workbench.engine.discovery import aind_docdb
from neuroglancer_workbench.engine.sources import SourceError, local_path
from neuroglancer_workbench.packs.models import DiscoverySpec

TS = "2026-01-0{}_13-00-00"
RECORDS = [
    {"name": f"HCR_7_{TS.format(1)}", "subject": {"subject_id": "7", "genotype": "Unknown"}},
    {
        "name": f"HCR_7_{TS.format(1)}_processed_{TS.format(5)}",
        "data_description": {
            "project_name": "P",
            "data_level": "derived",
            "modalities": [{"abbreviation": "SPIM"}],
        },
        "subject": {
            "subject_id": "7",
            "subject_details": {"genotype": "Cre/wt", "species": {"name": "Mus musculus"}},
        },
        "location": "s3://b/x",
    },
    {"name": f"HCR_7_{TS.format(1)}_processed_{TS.format(9)}", "subject": {"subject_id": "7"}},
    {"name": f"HCR_7_{TS.format(3)}_processed_{TS.format(4)}", "subject": {"subject_id": "7"}},
    {
        "name": "proj_release_2026-02-01_00-00-00",
        "data_description": {"subject_id": "7", "modality": [{"abbreviation": "SPIM"}]},
    },
    {"name": "odd name", "subject": {"subject_id": "8", "genotype": None, "species": {}}},
    {"location": "s3://b/no-name", "subject": {"subject_id": "8"}},
]


def _matches(record: dict[str, Any], query: dict[str, Any]) -> bool:
    """Evaluate the small subset of MongoDB filters the code uses.

    Parameters
    ----------
    record : dict
        Record.
    query : dict
        Filter with ``$or``, ``$in`` and plain equality.

    Returns
    -------
    bool
        Whether the record matches.
    """
    for field, want in query.items():
        if field == "$or":
            if not any(_matches(record, q) for q in want):
                return False
            continue
        if field == "$and":
            if not all(_matches(record, q) for q in want):
                return False
            continue
        have: Any = record
        for part in field.split("."):
            have = have.get(part) if isinstance(have, dict) else None
        if isinstance(want, dict):
            if have not in want["$in"]:
                return False
        elif have != want:
            return False
    return True


class FakeDocDB:
    """Answers DocDB REST queries from ``RECORDS``, recording each URL."""

    def __init__(self, records: list[dict[str, Any]] | None = None, reply: Any = None) -> None:  # noqa: ANN401
        """Store the records, or a fixed reply."""
        self.records = RECORDS if records is None else records
        self.reply = reply
        self.urls: list[str] = []

    def read_bytes(self, url: str) -> bytes:
        """Answer a query page.

        Parameters
        ----------
        url : str
            Request URL.

        Returns
        -------
        bytes
            JSON list of records.
        """
        self.urls.append(url)
        if self.reply is not None:
            return json.dumps(self.reply).encode()
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        found = [r for r in self.records if _matches(r, json.loads(q["filter"]))]
        skip, limit = int(q["skip"]), int(q["limit"])
        return json.dumps(found[skip : skip + limit]).encode()


def test_local_path_hashes_queries() -> None:
    """Query strings get a stable hash suffix; different queries get different files."""
    a = local_path("https://h/v1/x?filter=1")
    assert str(a).startswith("https/h/v1/x@q-") and a == local_path("https://h/v1/x?filter=1")
    assert a != local_path("https://h/v1/x?filter=2")
    assert str(local_path("https://h/v1/x")) == "https/h/v1/x"


def test_find_pages_and_rejects_non_lists() -> None:
    """Records are fetched a page at a time until a short page."""
    source = FakeDocDB()
    names = docdb.find(source, docdb.subject_filter("7"), {"name": 1}, page=2)
    assert len(names) == 5 and len(source.urls) == 3
    with pytest.raises(SourceError, match="returned dict, not a list"):
        docdb.find(FakeDocDB(reply={"error": "x"}), {}, {})


def test_parse_name() -> None:
    """Names split into platform, subject, acquisition and processing."""
    parts = docdb.parse_name(
        f"multiplane-ophys_7_{TS.format(1)}_processed_{TS.format(2)}_x_{TS.format(3)}"
    )
    assert parts == {
        "platform": "multiplane-ophys",
        "subject": "7",
        "acquired": TS.format(1),
        "process": f"processed_{TS.format(2)}_x",
        "processed": TS.format(3),
    }
    assert docdb.parse_name(f"HCR_7_{TS.format(1)}")["process"] == "raw"
    assert docdb.parse_name("odd name") is None


def _spec(**options: Any) -> DiscoverySpec:  # noqa: ANN401
    """Build an aind_docdb discovery spec.

    Parameters
    ----------
    **options : Any
        Adapter options.

    Returns
    -------
    DiscoverySpec
        The spec.
    """
    return DiscoverySpec(adapter="aind_docdb", key="mouse", options=options)


ROUNDS = {
    "pattern": r"HCR_{key}_(?P<acq>[\d_-]+)_processed_[\d_-]+",
    "number_by": "acq",
    "label": "R{n}",
}


def test_docdb_discovery() -> None:
    """Rounds are numbered by acquisition, newest processing wins, pins override."""
    fields = {
        "rounds": ROUNDS,
        "release": {"pattern": "proj_release_.*"},
        "none": {"pattern": "zz"},
    }
    record = aind_docdb(FakeDocDB(), _spec(fields=fields), "7")
    assert record == {
        "rounds": {
            "R1": f"HCR_7_{TS.format(1)}_processed_{TS.format(9)}",
            "R2": f"HCR_7_{TS.format(3)}_processed_{TS.format(4)}",
        },
        "release": "proj_release_2026-02-01_00-00-00",
    }
    pinned = {"rounds": {"R1": "mine"}, "release": "other"}
    record = aind_docdb(FakeDocDB(), _spec(fields=fields, pin=pinned), "7")
    assert record["rounds"]["R1"] == "mine" and record["release"] == "other"
    plain = aind_docdb(
        FakeDocDB(), _spec(fields={"r": {k: v for k, v in ROUNDS.items() if k != "label"}}), "7"
    )
    assert list(plain["r"]) == ["1", "2"]
    only_p = aind_docdb(
        FakeDocDB(), _spec(fields={"r": ROUNDS}, filter={"data_description.project_name": "P"}), "7"
    )
    assert only_p == {"r": {"R1": f"HCR_7_{TS.format(1)}_processed_{TS.format(5)}"}}
    # A filter with its own $or keeps the subject condition.
    either = {
        "$or": [{"data_description.project_name": "P"}, {"data_description.project_name": "Q"}]
    }
    source = FakeDocDB()
    assert aind_docdb(source, _spec(fields={"r": ROUNDS}, filter=either), "7") == only_p
    assert '"$and"' in parse_qs(urlparse(source.urls[0]).query)["filter"][0]
    # Pins cover assets DocDB doesn't index; dotted fields nest.
    fields = {
        "d.missing": {"pattern": "zz"},
        "r": {**ROUNDS, "pattern": "(?P<acq>zz)"},
        "d.rel": {"pattern": "proj_.*"},
    }
    pins = {"d.missing": "pinned", "r": {"R1": "x"}}
    assert aind_docdb(FakeDocDB(), _spec(fields=fields, pin=pins), "7") == {
        "d": {"missing": "pinned", "rel": "proj_release_2026-02-01_00-00-00"},
        "r": {"R1": "x"},
    }


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"r": {"pattern": "("}}, "bad pattern"),
        ({"r": {}}, "bad pattern"),
        ({"r": {**ROUNDS, "number_by": "zz"}}, "no group 'zz'"),
    ],
)
def test_docdb_discovery_errors(fields: dict[str, Any], message: str) -> None:
    """Malformed rules and unknown subjects are explained."""
    with pytest.raises(SourceError, match=message):
        aind_docdb(FakeDocDB(), _spec(fields=fields), "7")


def test_docdb_discovery_unknown_subject() -> None:
    """A subject without records is an error, not an empty record."""
    with pytest.raises(SourceError, match="no DocDB records for subject '99'"):
        aind_docdb(FakeDocDB(), _spec(fields={"r": ROUNDS}), "99")


def test_inventory_and_markdown() -> None:
    """Subjects get their real genotype and species; assets are grouped by kind."""
    summary = onboarding.inventory(FakeDocDB(), subjects=["7", "8"])
    assert summary["subjects"]["7"]["genotype"] == "Cre/wt"
    assert summary["subjects"]["7"]["species"] == "Mus musculus"
    assert summary["subjects"]["8"] == {
        "genotype": "",
        "species": "",
        "assets": {"(analysis)": 1, "(analysis) odd name": 1},
    }
    assert summary["subjects"]["7"]["assets"]["HCR processed"] == 3
    assert summary["subjects"]["7"]["assets"]["(analysis) proj_release"] == 1
    assert summary["projects"] == {"": 6, "P": 1}
    text = onboarding.markdown(summary, names=True)
    assert "# DocDB inventory: 7, 8" in text
    assert "| HCR | processed | derived | SPIM | 3 |" in text
    assert "| (analysis) | proj_release |  | SPIM | 1 |" in text
    assert f"- `HCR_7_{TS.format(1)}_processed_{TS.format(5)}` (7) s3://b/x" in text
    only = onboarding.markdown(onboarding.inventory(FakeDocDB(), projects=["P"]))
    assert only.startswith("# DocDB inventory: project P\n") and "## Assets\n" not in only
    with pytest.raises(ValueError, match="project name or at least one subject"):
        onboarding.inventory(FakeDocDB())


def _use(monkeypatch: pytest.MonkeyPatch, make: Callable[[], Any]) -> None:
    """Make the CLI read from a fake source.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Patcher.
    make : Callable
        Returns the source.
    """
    monkeypatch.setattr(cli, "HttpSource", lambda *_: make())


def test_cli_inspect(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pack_files: dict[str, Any],
    write_pack: Callable[[dict[str, Any]], Path],
) -> None:
    """``ngw project inspect`` prints Markdown or JSON, from arguments or a pack's aind block."""
    _use(monkeypatch, FakeDocDB)
    assert main(["project", "inspect", "--subject", "7"]) == 0
    assert "| 7 | Mus musculus | Cre/wt | 5 |" in capsys.readouterr().out
    assert main(["project", "inspect", "--project-name", "P", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["query"]["projects"] == ["P"]
    pack_files["project.yaml"]["aind"] = {"project_names": ["P"], "subjects": ["7"]}
    root = write_pack(pack_files)
    assert main(["project", "inspect", "--pack", str(root)]) == 0
    assert "project P · 7" in capsys.readouterr().out
    assert main(["project", "inspect"]) == 2
    pack_files["project.yaml"]["aind"] = {"nope": 1}
    assert main(["project", "inspect", "--pack", str(write_pack(pack_files))]) == 1
    _use(monkeypatch, lambda: FakeDocDB(reply={}))
    assert main(["project", "inspect", "--subject", "7"]) == 1
    assert "not a list of records" in capsys.readouterr().err


def test_fetch_fixture_records_discovery(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pack_files: dict[str, Any],
    write_pack: Callable[[dict[str, Any]], Path],
) -> None:
    """``--discover`` saves the queries discovery makes, so it replays offline."""
    _use(monkeypatch, FakeDocDB)
    pack_files["project.yaml"]["discovery"] = {
        "adapter": "aind_docdb",
        "key": "dataset",
        "fields": ["rounds"],
        "options": {"fields": {"rounds": ROUNDS}},
    }
    root = write_pack(pack_files)
    assert main(["project", "fetch-fixture", str(root), "--discover", "7"]) == 0
    saved = list((root / "fixtures" / "data" / "https").rglob("data_assets@q-*"))
    assert len(saved) == 1 and "wrote" in capsys.readouterr().out
    assert main(["project", "fetch-fixture", str(root), "--discover", "99"]) == 1
    assert "no DocDB records" in capsys.readouterr().err
    assert main(["project", "fetch-fixture", str(root)]) == 2
