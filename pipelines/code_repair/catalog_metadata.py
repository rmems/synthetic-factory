"""Manifest fields, per-source pin verification and canonical v2 row encoding."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import catalog as cat
from . import vocabulary as cv
from ._contract import bind_import_twin

V2_FORMAT = "code-repair-catalog/2"
# Reviewed seed bytes, including every canonical program ID, source and split.
REVIEWED_V2_PROGRAMS = "bb9675e6ad249fbe5e8877b6d19c41b1ccd9d744ee1c802e6f42c921ce5d8801"


def _missing_code(where: str) -> str:
    """Catalog metadata and program rows are told apart by the code, not only the prose."""

    if where.startswith(cat.CATALOG_FILENAME):
        return cv.FINDING_CATALOG_FIELD_MISSING
    return cv.FINDING_PROGRAM_FIELD_MISSING


def _invalid_code(where: str) -> str:
    if where.startswith(cat.CATALOG_FILENAME):
        return cv.FINDING_CATALOG_FIELD_INVALID
    return cv.FINDING_PROGRAM_FIELD_INVALID


def required_field(mapping: Any, key: str, kinds: type | tuple[type, ...], where: str) -> Any:
    """A required field of the expected type; refuses with a coded finding."""

    cv.refuse_when(
        not isinstance(mapping, dict), cv.FINDING_INPUT_NOT_AN_OBJECT, f"{where} must be an object"
    )
    cv.refuse_when(key not in mapping, _missing_code(where), f"{where}.{key} is missing")
    value = mapping[key]
    cv.refuse_when(
        (not isinstance(value, kinds)) or (isinstance(value, bool) and kinds is not bool),
        _invalid_code(where),
        f"{where}.{key} has the wrong type",
    )
    return value


def require_matching_source(program: cat.Program, meta: dict[str, Any]) -> None:
    """A program's upstream must be the catalog's upstream (Greptile on #196)."""

    sources = meta["sources"] if meta["format"] == V2_FORMAT else [meta["upstream"]]
    keys = ("repository", "commit", "license")
    cv.refuse_when(
        not any(all(program.upstream[k] == source[k] for k in keys) for source in sources),
        cv.FINDING_CATALOG_FIELD_INVALID,
        f"{program.program_id}: upstream contradicts {cat.CATALOG_FILENAME}",
    )


def payload_line(row: dict, meta: dict) -> bytes:
    pins = {key: meta[key] for key in ("catalog_sha256", "denylist_sha256")}
    cv.refuse_when(row.get("lineage") != pins, cv.FINDING_CATALOG_FIELD_INVALID,
                   f"{row['program_id']}: lineage contradicts {cat.CATALOG_FILENAME}")
    content = {k: v for k, v in row.items() if k != "lineage"}
    return (json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def _source_fields(source: dict) -> None:
    for key in ("repository", "commit", "license", "license_sha256"):
        required_field(source, key, str, cat.CATALOG_FILENAME)


def _v2_sources(meta: dict) -> None:
    sources = required_field(meta, "sources", list, cat.CATALOG_FILENAME)
    for source in sources:
        _source_fields(source)
    repositories = {source["repository"] for source in sources}
    licenses = " AND ".join(dict.fromkeys(source["license"] for source in sources))
    cv.refuse_when(len(repositories) < 2 or len(repositories) != len(sources),
                   cv.FINDING_CATALOG_FIELD_INVALID, "v2 requires distinct sources")
    cv.refuse_when(licenses != meta["upstream"].get("license"), cv.FINDING_CATALOG_FIELD_INVALID,
                   "inconsistent multi-source license")
    required_field(meta["upstream"], "license_sha256", str, cat.CATALOG_FILENAME)


def require_catalog_identity(meta: dict) -> None:
    for key, kinds in (("format", str), ("catalog_id", str), ("upstream", dict),
                       ("programs_sha256", str), ("program_count", int)):
        required_field(meta, key, kinds, cat.CATALOG_FILENAME)
    cv.refuse_when(meta["catalog_id"] == "python-repair-v2" and meta["format"] != V2_FORMAT,
                   cv.FINDING_CATALOG_FIELD_INVALID, "python-repair-v2 requires the v2 format")
    if meta["format"] == cv.CATALOG_FORMAT:
        _source_fields(meta["upstream"])
        return
    cv.refuse_when(meta["format"] != V2_FORMAT, cv.FINDING_CATALOG_FIELD_INVALID,
                   f"unsupported catalog format {meta['format']!r}")
    for key in ("catalog_sha256", "denylist_sha256"):
        digest = required_field(meta, key, str, cat.CATALOG_FILENAME)
        cv.refuse_when(re.fullmatch(r"[0-9a-f]{64}", digest) is None,
                       cv.FINDING_CATALOG_FIELD_INVALID, f"invalid {key}")
    cv.refuse_when(meta["programs_sha256"] != REVIEWED_V2_PROGRAMS, cv.FINDING_PROGRAMS_SHA_MISMATCH,
                   "programs_sha256 differs from the reviewed v2 seed artifact")
    required_field(meta, "split_policy", dict, cat.CATALOG_FILENAME)
    _v2_sources(meta)


def check_source_notices(data: bytes, sources: list) -> None:
    notices = []
    offset = 0
    for source in sources:
        size = required_field(source, "license_bytes", int, cat.CATALOG_FILENAME)
        notice = data[offset:offset + size]
        cv.refuse_when(size <= 0 or len(notice) != size or hashlib.sha256(notice).hexdigest() != source["license_sha256"],
                       cv.FINDING_CATALOG_FIELD_INVALID, "source notice digest mismatch")
        notices.append(notice)
        offset += size + 1
    cv.refuse_when(b"\n".join(notices) != data, cv.FINDING_CATALOG_FIELD_INVALID,
                   "source notices do not reproduce the license bundle")


bind_import_twin(__name__)
