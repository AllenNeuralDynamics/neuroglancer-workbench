"""S0: candidate assets from DocDB, one row per asset, refreshed incrementally.

A *family* is a kind of dataset with its own S3 layout and features (``hcr``, ``smartspim``,
``exaspim``, ``mri``, ``template``). Each family is a DocDB filter, mostly on the asset name.
Rows hold the identity and metadata that the features need, flattened from schema 1 and 2
records alike.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from neuroglancer_workbench.engine.docdb import Poster, aggregate, parse_name

from .store import ASSETS, read_rows, write_rows

FAMILIES: dict[str, dict[str, Any]] = {
    "hcr": {"name": {"$regex": "^HCR_.*_processed_"}},
    "smartspim": {"name": {"$regex": "^SmartSPIM_.*_stitched_"}},
    "exaspim": {"name": {"$regex": "^exaSPIM_.*_fusion_"}},
    # Processed MRI is named <subject>_<acquired>_processed_<time>, without a platform.
    "mri": {
        "name": {"$regex": "^[0-9]+_.*_processed_"},
        "data_description.modalities.abbreviation": "MRI",
    },
    "template": {"name": {"$regex": "^KimLab-DevCCF"}},
}
_TIME = r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}"
# Names parse_name rejects: <subject>_<acquired>[_<process>_<time>], or <label>_<time>.
_UNPREFIXED = re.compile(
    rf"^(?P<subject>\d+)_(?P<acquired>{_TIME})(?:_(?P<process>.+)_(?P<processed>{_TIME}))?$"
)
_LABELLED = re.compile(rf"^(?P<label>.+?)_(?P<acquired>{_TIME})$")


def _either(*fields: str) -> Any:  # noqa: ANN401
    """Return a ``$ifNull`` expression taking the first present field.

    Parameters
    ----------
    *fields : str
        Field paths, preferred first (schema 2, then schema 1).

    Returns
    -------
    Any
        Aggregation expression.
    """
    expression: Any = f"${fields[-1]}"
    for name in reversed(fields[:-1]):
        expression = {"$ifNull": [f"${name}", expression]}
    return expression


PROJECTION = {
    "_id": 0,
    "name": 1,
    "location": 1,
    "last_modified": "$_last_modified",
    "subject_id": _either("subject.subject_id", "data_description.subject_id"),
    "genotype": _either("subject.subject_details.genotype", "subject.genotype"),
    "species": _either("subject.subject_details.species.name", "subject.species.name"),
    "date_of_birth": _either("subject.subject_details.date_of_birth", "subject.date_of_birth"),
    "sex": _either("subject.subject_details.sex", "subject.sex"),
    "project_name": "$data_description.project_name",
    "modalities": "$data_description.modalities.abbreviation",
    "data_level": "$data_description.data_level",
    "subject_procedures": "$procedures.subject_procedures",
}


def query(family: str, since: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Build the aggregation pipeline for one family.

    Parameters
    ----------
    family : str
        Key of ``FAMILIES``.
    since : str or None
        Only records modified after this ISO time.
    limit : int or None
        Only the first N records by name.

    Returns
    -------
    list[dict]
        Pipeline stages.
    """
    match = dict(FAMILIES[family])
    if since:
        match["_last_modified"] = {"$gt": since}
    head = [{"$limit": limit}] if limit is not None else []
    return [{"$match": match}, {"$sort": {"name": 1}}, *head, {"$project": PROJECTION}]


def injections(procedures: Any) -> tuple[list[str], list[str]]:  # noqa: ANN401
    """Collect injected materials and target structures from subject procedures.

    Schema 1 and 2 nest injections differently, so this walks the whole tree for objects that
    hold ``injection_materials``.

    Parameters
    ----------
    procedures : Any
        ``procedures.subject_procedures`` of a record.

    Returns
    -------
    tuple[list[str], list[str]]
        Sorted unique material names and target structure acronyms (or names).
    """
    materials: set[str] = set()
    targets: set[str] = set()
    stack = [procedures]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            if "injection_materials" in node:
                for material in node.get("injection_materials") or []:
                    if isinstance(material, dict) and material.get("name"):
                        materials.add(str(material["name"]).strip())
                target = node.get("targeted_structure")
                if isinstance(target, dict):
                    target = target.get("acronym") or target.get("name")
                if target:
                    targets.add(str(target).strip())
            stack.extend(node.values())
    return sorted(materials), sorted(targets)


def _age_days(date_of_birth: Any, acquired: str) -> int | None:  # noqa: ANN401
    """Return the age in days at acquisition.

    Parameters
    ----------
    date_of_birth : Any
        ISO date (or datetime) text.
    acquired : str
        Acquisition time from the asset name, ``YYYY-MM-DD_HH-MM-SS``.

    Returns
    -------
    int or None
        Days, or None if either date is missing or malformed.
    """
    try:
        born = date.fromisoformat(str(date_of_birth)[:10])
        return (date.fromisoformat(acquired[:10]) - born).days
    except (TypeError, ValueError):
        return None


def name_parts(name: str, modalities: list[str]) -> dict[str, str] | None:
    """Split an asset name into platform, subject, acquisition and processing time.

    Besides the a/ND convention (``<platform>_<subject>_<acquired>…``), accepts processed
    names without a platform (MRI, which then takes the first modality) and labelled
    resources such as ``KimLab-DevCCF-v1_<time>`` (the label is the platform, with no subject).

    Parameters
    ----------
    name : str
        Asset name.
    modalities : list[str]
        Modality abbreviations of the record.

    Returns
    -------
    dict or None
        ``platform``, ``subject``, ``acquired`` and ``processed``; None for other names.
    """
    parts = parse_name(name)
    if parts:
        return parts
    match = _UNPREFIXED.match(name)
    if match:
        return {
            "platform": modalities[0] if modalities else "",
            "subject": match["subject"],
            "acquired": match["acquired"],
            "processed": match["processed"] or "",
        }
    match = _LABELLED.match(name)
    if match:
        return {
            "platform": match["label"],
            "subject": "",
            "acquired": match["acquired"],
            "processed": "",
        }
    return None


def flatten(record: dict[str, Any], family: str) -> dict[str, Any] | None:
    """Turn a projected DocDB record into an asset row.

    Parameters
    ----------
    record : dict
        Record projected with ``PROJECTION``.
    family : str
        Family it was queried for.

    Returns
    -------
    dict or None
        Row, or None for names that can't be parsed or records without a location.
    """
    modalities = [m for m in record.get("modalities") or [] if isinstance(m, str)]
    parts = name_parts(record.get("name", ""), modalities)
    if not parts or not record.get("location"):
        return None
    materials, targets = injections(record.get("subject_procedures"))
    return {
        "name": record["name"],
        "family": family,
        "location": str(record["location"]).rstrip("/"),
        "last_modified": record.get("last_modified"),
        "platform": parts["platform"],
        "subject_id": str(record.get("subject_id") or parts["subject"]) or None,
        "acquired": parts["acquired"],
        "processed": parts["processed"],
        "genotype": record.get("genotype"),
        "species": record.get("species"),
        "sex": record.get("sex"),
        "age_days": _age_days(record.get("date_of_birth"), parts["acquired"]),
        "project_name": record.get("project_name"),
        "modalities": modalities,
        "data_level": record.get("data_level"),
        "injection_materials": materials,
        "injection_targets": targets,
    }


def mark_latest(rows: list[dict[str, Any]]) -> None:
    """Flag the newest processing of each acquisition (``latest``), in place.

    Parameters
    ----------
    rows : list[dict]
        Asset rows.
    """
    newest: dict[tuple[str, str, str], str] = {}
    for row in rows:
        key = (row["platform"], row["subject_id"], row["acquired"])
        newest[key] = max(newest.get(key, ""), row["processed"] or "")
    for row in rows:
        key = (row["platform"], row["subject_id"], row["acquired"])
        row["latest"] = (row["processed"] or "") == newest[key]


def update_catalog(
    directory: Path,
    families: Iterable[str],
    full: bool = False,
    post: Poster | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Refresh ``assets.parquet`` from DocDB.

    Without ``full``, only records modified since the newest ``last_modified`` already held
    (per family) are fetched and merged by name; asset names are immutable, so rows are
    replaced, never duplicated.

    Parameters
    ----------
    directory : Path
        Atlas directory.
    families : Iterable[str]
        Families to refresh; rows of other families are kept.
    full : bool
        Fetch everything again.
    post : Poster or None
        DocDB transport (for tests).
    limit : int or None
        Keep only the first N assets of each family (quick runs).

    Returns
    -------
    tuple[list[dict], int]
        All rows, and how many were fetched this time.

    Raises
    ------
    KeyError
        For an unknown family.
    """
    families = list(families)
    unknown = [f for f in families if f not in FAMILIES]
    if unknown:
        raise KeyError(f"unknown families {unknown}; known: {sorted(FAMILIES)}")
    rows = {r["name"]: r for r in read_rows(directory / ASSETS)}
    fetched = 0
    for family in families:
        if full or limit is not None:
            for name in [n for n, r in rows.items() if r["family"] == family]:
                del rows[name]
        held = [r["last_modified"] or "" for r in rows.values() if r["family"] == family]
        since = max(held) if held else None
        records = aggregate(query(family, since, limit), post=post)
        for record in records:
            row = flatten(record, family)
            if row:
                rows[row["name"]] = row
                fetched += 1
    out = sorted(rows.values(), key=lambda r: r["name"])
    mark_latest(out)
    write_rows(directory / ASSETS, out)
    return out, fetched


# Driver (or transgene) gene -> labelled class; matched case-insensitively at the gene's start.
CLASS_RULES: list[tuple[str, str]] = [
    (
        r"Slc32a1|Gad1|Gad2|Vgat|Dlx[56]|Sst|Pvalb|Vip|Lamp5|Ndnf|Htr3a|Npy|Cck|Chodl"
        r"|Drd1|Drd2|Adora2a|Pdyn|Penk|Prkcd",
        "inhibitory",
    ),
    (
        r"Slc17a[67]|Emx1|Cux2|Rorb|Scnn1a|Rbp4|Tlx3|Sim1|Fezf2|Ntsr1|Nr5a1|Tle4|Camk2a|Vglut",
        "excitatory",
    ),
    (r"Dbh|Th-|Slc6a3|Dat|Chat|Slc6a4|Sert|Tph2|Slc18a3", "neuromodulatory"),
    (r"Aldh1l1|Gfap|Olig2|Pdgfra|Cx3cr1|Sox10", "glia"),
    (r"Snap25|Syn1|Baf53b|Elavl", "pan-neuronal"),
    (r"Fos|Arc-|Npas4", "activity-tagged"),
]
_DRIVER = re.compile(
    r"([A-Za-z][\w.]*?)-(?:[\w]+-)*?i?(?:CreERT2|CreER|Cre|FlpO|Flp|Dre|tTA)(?![A-Za-z0-9])"
)
# Cre-dependent reporters with no driver: cells are labelled by injected Cre (or not at all).
_REPORTER = re.compile(r"\b(Ai\d+|Oi\d+|RCL-|TIT2L|TICL|H11-)", re.IGNORECASE)


def _rule(gene: str) -> str | None:
    """Return the labelled class of a driver or transgene gene.

    Parameters
    ----------
    gene : str
        Gene symbol (e.g. ``Slc32a1``, ``VGAT``).

    Returns
    -------
    str or None
        Class, or None when no rule matches.
    """
    for pattern, label in CLASS_RULES:
        if re.match(pattern, gene + "-", re.IGNORECASE):
            return label
    return None


def genotype_class(genotype: str | None) -> tuple[str, str | None]:
    """Guess which cells a genotype labels, from its driver line.

    Parameters
    ----------
    genotype : str or None
        Subject genotype, e.g. ``Slc32a1-IRES-Cre/wt;Oi1(TIT2L-jGCaMP8s-...)/wt``.

    Returns
    -------
    tuple[str, str or None]
        Labelled class (``inhibitory``, ``excitatory``, ``neuromodulatory``, ``glia``,
        ``pan-neuronal``, ``activity-tagged``, ``reporter-only``, ``wild-type``, ``other`` or
        ``unknown``) and the driver gene.
    """
    if not genotype or not str(genotype).strip():
        return "unknown", None
    text = str(genotype).strip()
    driver_match = _DRIVER.search(text)
    if driver_match:
        driver = driver_match.group(1)
        return _rule(driver) or "other", driver
    if re.fullmatch(r"(wt|WT|wild[- ]?type)(/(wt|WT))?", text):
        return "wild-type", None
    transgene = re.match(r"([A-Za-z][A-Za-z0-9]*)-", text)
    label = _rule(transgene.group(1)) if transgene else None
    if transgene and label:  # a transgene without Cre, e.g. VGAT-ChR2-YFP
        return label, transgene.group(1)
    if _REPORTER.search(text):
        return "reporter-only", None
    return "other", None
