"""Onboarding: summarize what DocDB holds for a project or subjects, to start a pack from."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from .engine import docdb
from .engine.sources import DataSource

PROJECTION = {
    "name": 1,
    "location": 1,
    "data_description.project_name": 1,
    "data_description.data_level": 1,
    "data_description.subject_id": 1,
    "data_description.modalities.abbreviation": 1,
    "data_description.modality.abbreviation": 1,
    "subject.subject_id": 1,
    "subject.genotype": 1,
    "subject.species.name": 1,
    "subject.subject_details.genotype": 1,
    "subject.subject_details.species.name": 1,
}


def _modalities(record: dict[str, Any]) -> list[str]:
    """Modality abbreviations of a record (schema 1 ``modality`` or 2 ``modalities``).

    Parameters
    ----------
    record : dict
        DocDB record.

    Returns
    -------
    list[str]
        Abbreviations.
    """
    dd = record.get("data_description") or {}
    values = dd.get("modalities") or dd.get("modality") or []
    values = values if isinstance(values, list) else [values]
    return [str(v["abbreviation"]) for v in values if isinstance(v, dict) and v.get("abbreviation")]


def _subject(record: dict[str, Any]) -> tuple[str, str, str]:
    """Subject id, genotype and species of a record (schema 1 or 2 layout).

    Parameters
    ----------
    record : dict
        DocDB record.

    Returns
    -------
    tuple[str, str, str]
        Id, genotype and species; empty when absent.
    """
    subject = record.get("subject") or {}
    details = subject.get("subject_details") or {}
    sid = subject.get("subject_id") or (record.get("data_description") or {}).get("subject_id")
    genotype = subject.get("genotype") or details.get("genotype")
    species = (subject.get("species") or details.get("species") or {}).get("name")
    return str(sid or ""), _known(genotype), _known(species)


def _known(value: Any) -> str:  # noqa: ANN401
    """Text of a metadata value, empty for missing or placeholder values.

    Parameters
    ----------
    value : Any
        Value.

    Returns
    -------
    str
        The text, or "" for None, "None" and "Unknown".
    """
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in ("none", "unknown") else text


def inventory(
    source: DataSource, projects: Sequence[str] = (), subjects: Sequence[str] = ()
) -> dict[str, Any]:
    """Collect a project's (or subjects') DocDB records into an onboarding summary.

    Parameters
    ----------
    source : DataSource
        Reads the DocDB API.
    projects : Sequence[str]
        ``data_description.project_name`` values to match (e.g. ``OpenScope``).
    subjects : Sequence[str]
        Subject ids to match (with projects: records of those subjects in those projects).

    Returns
    -------
    dict
        ``query``, ``projects``, ``subjects`` (id -> genotype, species, asset counts) and
        ``assets`` (one row per record: name, subject, platform, process, level,
        modalities, location).

    Raises
    ------
    ValueError
        If neither a project nor a subject is given.
    """
    if not projects and not subjects:
        raise ValueError("give a project name or at least one subject")
    query: dict[str, Any] = {}
    if projects:
        query["data_description.project_name"] = {"$in": list(projects)}
    if subjects:
        query["$or"] = [
            {"subject.subject_id": {"$in": list(subjects)}},
            {"data_description.subject_id": {"$in": list(subjects)}},
        ]
    records = docdb.find(source, query, PROJECTION)
    assets: list[dict[str, str]] = []
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    values: dict[str, dict[str, Counter[str]]] = defaultdict(
        lambda: {"genotype": Counter(), "species": Counter()}
    )
    found: Counter[str] = Counter()
    for record in records:
        name = str(record.get("name", ""))
        sid, genotype, species = _subject(record)
        parts = docdb.parse_name(name) or {}
        dd = record.get("data_description") or {}
        platform = parts.get("platform", "") if parts.get("subject") == sid else "(analysis)"
        process = parts.get("process", "") if platform != "(analysis)" else name.rsplit("_", 2)[0]
        found[str(dd.get("project_name") or "")] += 1
        values[sid]["genotype"][genotype] += bool(genotype)
        values[sid]["species"][species] += bool(species)
        counts[sid][f"{platform} {process}".strip()] += 1
        assets.append({
            "name": name,
            "subject": sid,
            "platform": platform,
            "process": process,
            "level": str(dd.get("data_level") or ""),
            "modalities": ",".join(_modalities(record)),
            "location": str(record.get("location", "")),
        })

    def top(c: Counter[str]) -> str:
        """Most common real value.

        Parameters
        ----------
        c : Counter
            Value counts (placeholders counted as 0).

        Returns
        -------
        str
            The value, or "".
        """
        best = [k for k, n in c.most_common() if n and k]
        return best[0] if best else ""

    return {
        "query": {"projects": list(projects), "subjects": list(subjects)},
        "projects": dict(found.most_common()),
        "subjects": {
            sid: {
                "genotype": top(values[sid]["genotype"]),
                "species": top(values[sid]["species"]),
                "assets": dict(sorted(counts[sid].items())),
            }
            for sid in sorted(counts)
        },
        "assets": assets,
    }


def markdown(summary: dict[str, Any], names: bool = False) -> str:
    """Render an inventory as Markdown: subjects, then asset kinds (and names).

    Parameters
    ----------
    summary : dict
        From :func:`inventory`.
    names : bool
        List every asset name per kind.

    Returns
    -------
    str
        The report.
    """
    q = summary["query"]
    scope = " · ".join(
        x for x in (", ".join(q["projects"]) and f"project {', '.join(q['projects'])}",
                    ", ".join(q["subjects"])) if x
    )  # fmt: skip
    lines = [f"# DocDB inventory: {scope}", ""]
    lines.append(f"{len(summary['assets'])} records. Projects: ")
    lines[-1] += ", ".join(f"{k or '(none)'} ({v})" for k, v in summary["projects"].items())
    lines += [
        "",
        "## Subjects",
        "",
        "| Subject | Species | Genotype | Assets |",
        "|---|---|---|---|",
    ]
    for sid, s in summary["subjects"].items():
        count = sum(s["assets"].values())
        lines.append(f"| {sid or '(none)'} | {s['species']} | {s['genotype']} | {count} |")
    kinds: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for asset in summary["assets"]:
        kinds[asset["platform"], asset["process"]].append(asset)
    lines += ["", "## Asset kinds", "", "| Platform | Process | Level | Modalities | Assets |"]
    lines.append("|---|---|---|---|---|")
    for (platform, process), rows in sorted(kinds.items()):
        levels = ",".join(sorted({r["level"] for r in rows if r["level"]}))
        mods = ",".join(sorted({m for r in rows for m in r["modalities"].split(",") if m}))
        lines.append(f"| {platform} | {process} | {levels} | {mods} | {len(rows)} |")
    if names:
        lines += ["", "## Assets", ""]
        for (platform, process), rows in sorted(kinds.items()):
            lines.append(f"### {platform} {process}".rstrip())
            lines += [f"- `{r['name']}` ({r['subject']}) {r['location']}" for r in rows]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
