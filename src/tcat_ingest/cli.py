"""`tcat-ingest`: the CLI, split out of tcat_coox/tools.py on 2026-09-08 by call graph --
every name here is reachable from this tool's registration and no other tool's.

The original tools.py docstring, for the record:

---

The three conforming commands this spoke provides.

    tcat-ingest-coox     --manifest <dataset.json>      -> canonical artifact
    tcat-calibrate-coox  --in RAW --in CAL              -> derived artifact
    tcat-fit-coox        --in CONC [--in CONC ...]      -> uncertainty ensemble

Each is checked black-box against the hub's declaration:

    tcat-conform tcat-fit-coox --as tcat-fit

The contract obligations -- exactly one artifact id on stdout, deterministic
ids, `--dry-run` that writes nothing, atomic commit, a provenance record -- are
carried by the SDK's `Tool`. What is left here is the three things only this
spoke knows: its flags, which of them enter the hash, and what to write.
"""

from __future__ import annotations
import argparse
import json
import os
import shutil
from pathlib import Path
from tcat_ingest import __version__  # noqa: E402
from tcat_tool.sdk.contract import RunContext, Tool, ToolError, entry_point
from tcat_kinetics._cli import _short_name  # noqa: F401

#: This repository, stamped into every record this tool writes (not hashed:
#: the identity is the source digest; this says where that source lives).
SPOKE = "tcat-ingest"


#: The default converter: the one every artifact minted before contract 0.7.0 was
#: hashed with, so it stays the default and those ids stay what they were.
CONVERTER = "ms-csv"

#: The converters this spoke implements, from the hub's `converters` registry.
#: `ms-csv`: one mass-spectrometer workbook layout, from the campaign this spoke grew out of.
#: `csv` (contract 0.7.0, tcat-ingest#9): a pass-through for a CSV that is
#: already canonical -- a potentiostat, a flow meter, a thermocouple logger --
#: whose header must carry every column the dataset's channels declare. Both copy
#: the bytes verbatim after the checksum check; the registry value is hashed, so
#: a non-MS record is no longer minted under an MS converter's name.
CONVERTERS = ("ms-csv", "csv")


def _ingest_name(args, _inputs) -> str:
    """Name an ingest artifact after the dataset it ingests.

    Without this the name segment falls back to the tool prefix, and every
    ingested artifact reads `canon-canon-<date>-<hash>` -- which is a valid id
    that tells a human nothing about which run it holds.
    """
    import json as _json

    document = _json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    return _short_name(document.get("dataset_id", "dataset"))


def _ingest_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--manifest", required=True, metavar="PATH",
                   help="dataset document to ingest (the one exception to "
                        "inputs-are-ids: this is what mints the first id)")
    p.add_argument("--converter", default=CONVERTER, choices=CONVERTERS,
                   help="converter from the hub's `converters` registry: `ms-csv` (a PSU "
                        "MS workbook export; the default) or `csv` (a CSV that is already "
                        "canonical, checked against the dataset's declared channels)")


def _ingest_hashed(args, params: dict) -> dict:
    """Hash the converter, the dataset id, and the source checksums.

    The checksums are the point: two runs of this tool over the same manifest
    must agree, and if the bytes under the manifest change the id must change
    with them. Matches the hub's `ingest.tool.json` declaration exactly.
    """
    out = dict(params)
    document = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    out.setdefault("converter", args.converter)
    out.setdefault("dataset_id", document.get("dataset_id", "unknown"))
    out.setdefault(
        "source_sha256",
        sorted(f["sha256"] for f in document.get("files", []) if "sha256" in f),
    )
    return out


def _ingest(ctx: RunContext) -> None:
    manifest = Path(ctx.args.manifest).resolve()
    document = json.loads(manifest.read_text(encoding="utf-8"))
    ctx.log(f"ingesting {document.get('dataset_id')} from {manifest.name}")

    _validate_or_raise(document, "dataset")

    root = manifest.parent
    while root != root.parent and not (root / ".standard-version").exists():
        root = root.parent

    entries = document.get("files", [])
    if len(entries) != 1:
        raise ToolError(
            f"this converter handles one file per dataset; {document.get('dataset_id')} "
            f"lists {len(entries)}"
        )
    entry = entries[0]
    if "path" in entry:
        source = (root / entry["path"]).resolve()
        if not source.exists():
            raise ToolError(f"{entry['path']} does not exist under {root}")
    else:
        # Not path-form, so the bytes are elsewhere. Fetching is automatic rather
        # than flag-gated on purpose: a `--fetch` flag would be a new parameter,
        # and a parameter that changes nothing about the OUTPUT must not be
        # hashed, so declaring one would mean explaining an exception. The
        # location is not part of this tool's identity -- `_ingest_hashed` hashes
        # the converter, the dataset id and the source checksums, and nothing
        # about where the bytes came from -- so a fetched run and a local run
        # mint the same id, which is the property the whole location design rests
        # on.
        from tcat_tool.sdk.locate import fetch_entry
        from tcat_data import ManifestEntry

        cache = Path(os.environ.get("TCAT_FETCH_CACHE", Path.home() / ".tcat" / "fetch"))
        source = fetch_entry(ManifestEntry.from_dict(entry), cache=cache)

    # Belt and braces on the fetched path -- fetch_entry has already verified --
    # and the only check there is on the local path.
    _check_sha256(source, entry["sha256"])
    # NOT source.name: a fetched file is named by its digest, because the fetch
    # cache is content-addressed. The artifact must list the same filename
    # whether the bytes came from the repository or from a host.
    from tcat_tool.sdk.locate import filename_for
    from tcat_data import ManifestEntry as _ME

    if ctx.args.converter == "csv":
        _check_declared_columns(source, document)
    shutil.copy2(source, ctx.workdir / filename_for(_ME.from_dict(entry)))
    (ctx.workdir / "dataset.json").write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8"
    )
    ctx.log(f"checksum verified; copied {source.name}")


def _check_declared_columns(source: Path, document: dict) -> None:
    """The one check the `csv` pass-through makes beyond the checksum: every
    column the dataset's channels declare (and every sigma column they point at)
    is in the header. A declared channel with no column would validate as a
    document and then fail in the first tool that read it, far from the cause."""
    import csv

    with source.open(encoding="utf-8", newline="") as fh:
        try:
            header = next(csv.reader(fh))
        except StopIteration:
            raise ToolError(f"{source.name}: empty file; the `csv` converter needs a header row")
    present = {h.strip() for h in header}
    channels = document.get("channels") or {}
    wanted = list(channels) + [
        c["uncertainty"]["column"] for c in channels.values()
        if isinstance(c, dict) and isinstance(c.get("uncertainty"), dict)
        and c["uncertainty"].get("column")]
    missing = [name for name in wanted if name not in present]
    if missing:
        raise ToolError(
            f"{source.name}: the dataset declares channel column(s) the header lacks: "
            f"{', '.join(missing)}.\n  header: {', '.join(header)}\n"
            "The `csv` converter copies bytes as they are, so the columns must already be "
            "the ones the channels name; fix the header or the channels block.")


def _validate_or_raise(document, kind):
    from tcat_data import validate_dataset

    report = validate_dataset(document) if kind == "dataset" else None
    if report is not None and not report.ok:
        raise ToolError(
            f"the manifest does not validate against the data standard:\n{report.render()}"
        )


def _check_sha256(path: Path, expected: str) -> None:
    import hashlib

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected:
        raise ToolError(
            f"{path.name}: checksum mismatch.\n  manifest: {expected}\n  file:     {digest}\n"
            "The bytes are not the ones the manifest describes; ingesting them would "
            "put a wrong artifact under a correct-looking id."
        )


INGEST = Tool(
    spoke=SPOKE,
    version=__version__,
    # The tcat-* libraries whose source is part of this tool's identity. Declared,
    # and a test asserts the declaration covers the measured import closure.
    libraries=("tcat_kinetics",),  # only for the shared CLI helpers in tcat_kinetics._cli
    name="tcat-ingest",
    prefix="canon",
    help="Ingest a dataset's raw file into a canonical artifact through a declared "
         "converter (`ms-csv`, a PSU MS workbook export, or `csv`, a CSV that is already "
         "canonical), verifying the manifest's checksum first.",
    run=_ingest,
    min_inputs=0,
    max_inputs=0,
    add_arguments=_ingest_arguments,
    hashed_parameters=_ingest_hashed,
    artifact_name=_ingest_name,
    default_durability="durable",
    notes="Verifies the manifest's checksum before copying; `csv` also checks the header "
          "against the declared channels.",
)


ingest_main = entry_point(INGEST)

