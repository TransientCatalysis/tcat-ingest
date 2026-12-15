"""`tcat-ingest`: the CLI, split out of a campaign's tools module on 2026-09-08 by call graph --
every name here is reachable from this tool's registration and no other tool's.

It is checked black-box against the hub's declaration:

    tcat-conform tcat-ingest --as tcat-ingest

The contract obligations -- exactly one artifact id on stdout, deterministic
ids, `--dry-run` that writes nothing, atomic commit, a provenance record -- are
carried by the SDK's `Tool`. What is left here is the three things only this
tool knows: its flags, which of them enter the hash, and what to write.
"""

from __future__ import annotations
import argparse
import json
import os
import shutil
from pathlib import Path
from tcat_ingest import __version__  # noqa: E402
from tcat_tool.sdk.contract import RunContext, Tool, ToolError, entry_point
from tcat_tool.sdk import short_name

#: This repository, stamped into every record this tool writes (not hashed:
#: the identity is the source digest; this says where that source lives).
SPOKE = "tcat-ingest"


#: There is no default converter. `ms-csv` used to be one, so an ingest that
#: named nothing was hashed and recorded as a mass-spectrometer workbook whatever
#: the file was (tcat-ingest#9 found a potentiostat CSV minted that way). The
#: converter is the claim the artifact makes about how its bytes were checked, so
#: the caller states it.

#: The converters this spoke implements, from the hub's `converters` registry.
#: `ms-csv`: one mass-spectrometer workbook layout, from the campaign this spoke grew out of.
#: `csv` (contract 0.7.0, tcat-ingest#9): a pass-through for a CSV that is
#: already canonical -- a potentiostat, a flow meter, a thermocouple logger --
#: whose header must carry every column the dataset's channels declare.
#: `ir-spectra`: a pass-through for a spectral container that is already canonical
#: (one Zarr group in one ZIP file, the layout `tcat-spectra` writes), whose
#: structure is checked against the dataset's channels and declared shape.
#: `xas`: a pass-through for an XAS sweep stack that is already canonical (one Zarr
#: group in one ZIP, the layout `tcat-xafs` writes: detector channels per sweep and
#: energy, a time per point), checked against the dataset's channels and shape. The
#: data spoke packs the beamline's files; nothing here reads a beamline format.
#: All four copy the bytes verbatim after the checksum check; the registry value
#: is hashed, so a record is minted under the name of the check that was made.
CONVERTERS = ("ms-csv", "csv", "ir-spectra", "xas")

#: Dataset fields that describe the record to a READER and that no tool computes
#: from. Everything NOT listed here enters the artifact id -- a deny-list, so a
#: field added to the data standard later is hashed by default, and forgetting to
#: list a new prose field costs a re-hash rather than a stale artifact.
#:
#: `notes` is the only entry, and the reason is its definition in the data
#: standard: "free-text narrative", the one top-level field that carries no
#: structure a program could read. A typo fixed in it should not re-mint a
#: campaign. Every other field stays hashed, including the ones that look
#: administrative: a derived dataset INHERITS `access_status`, `license` and
#: `personnel`; `status_reason` qualifies a hashed `status`; `reaction_system`
#: and `catalyst_family` are grouping keys a registry joins on; `extensions` is
#: read by sensor models. When in doubt, a field is hashed.
#:
#: The cost of the one exception is stated in the declaration: the artifact's
#: `dataset.json` carries the `notes` of the FIRST ingest, and the data spoke's
#: own record is the authority for prose.
DATASET_PROSE = frozenset({"notes"})

#: Fields of one manifest entry that say WHERE the bytes are (or describe them
#: in prose), not WHAT they are. A dataset whose file moved from the repository
#: to a host is the same dataset -- the checksum proves it -- so a fetched run
#: and a local run must mint one id. What the location DOES decide about the
#: output is the file's name inside the artifact, and that is hashed in its
#: place (`filename`).
ENTRY_UNHASHED = frozenset({"path", "url", "lfs_oid", "uri", "notes"})

#: Names this tool derives from the manifest or takes from its own flag. A
#: `--param` of the same name would enter the hash in place of the derived
#: value, while the run still read the flag and the manifest -- so the id would
#: describe one computation and the artifact another. Refused by name.
DERIVED = ("converter", "dataset_id", "source_sha256", "manifest")


def _ingest_name(args, _inputs) -> str:
    """Name an ingest artifact after the dataset it ingests.

    Without this the name segment falls back to the tool prefix, and every
    ingested artifact reads `canon-canon-<date>-<hash>` -- which is a valid id
    that tells a human nothing about which run it holds.
    """
    import json as _json

    document = _json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    return short_name(document.get("dataset_id", "dataset"))


def _ingest_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--manifest", required=True, metavar="PATH",
                   help="dataset document to ingest (the one exception to "
                        "inputs-are-ids: this is what mints the first id)")
    p.add_argument("--converter", required=True, choices=CONVERTERS,
                   help="REQUIRED; hashed. Converter from the hub's `converters` registry: "
                        "`ms-csv` (a checksum-verified copy of one mass-spectrometer export "
                        "layout, a CSV with a time column per species), `csv` (a CSV that is already "
                        "canonical, checked against the dataset's declared channels), "
                        "`ir-spectra` (a spectral container that is already canonical: "
                        "one Zarr group in one ZIP file, checked against the dataset's "
                        "declared channels and shape) or `xas` (an XAS sweep stack that is "
                        "already canonical, the layout tcat-xafs writes, checked the same way)")


def _entry_filename(entry: dict) -> str | None:
    """The name the file will have inside the artifact, or None for an entry with
    no location (which validation refuses in the run; a dry run still plans)."""
    from types import SimpleNamespace

    from tcat_tool.sdk.locate import filename_for

    if not isinstance(entry, dict):
        return None
    try:
        return filename_for(SimpleNamespace(
            path=entry.get("path"), uri=entry.get("uri"), url=entry.get("url")))
    except Exception:
        return None


def hashed_manifest(document: dict) -> dict:
    """What of a dataset document enters the artifact id: everything but prose.

    The tool writes the document into the artifact as `dataset.json`, so every
    field of it is output. Hashing only the dataset id and the file checksums
    let a manifest whose protocol, channels or provenance had been edited come
    back from the cache as the OLD record under an id that looked right.

    The top level is filtered by `DATASET_PROSE`; each file entry loses its
    location and prose (`ENTRY_UNHASHED`) and gains the `filename` the location
    implies. Key order and whitespace cannot matter: the value is a parsed
    document, and the shared rule in `tcat_data.ids` sorts keys before hashing.
    """
    body = {k: v for k, v in document.items() if k not in DATASET_PROSE}
    files = document.get("files")
    if isinstance(files, list):
        body["files"] = [
            {**{k: v for k, v in entry.items() if k not in ENTRY_UNHASHED},
             "filename": _entry_filename(entry)}
            if isinstance(entry, dict) else entry
            for entry in files
        ]
    return body


def _ingest_hashed(args, params: dict) -> dict:
    """Hash the converter and the manifest document's content.

    `manifest` is the document minus its prose (`hashed_manifest`): two runs of
    this tool over the same record must agree wherever the file sits and however
    its JSON is laid out, and a change to anything the record SAYS must change
    the id. `dataset_id` and `source_sha256` are kept beside it although the body
    contains both -- they are what a reader of a provenance record looks for
    first. Matches the hub's `ingest.tool.json` declaration exactly.
    """
    shadowed = [name for name in DERIVED if name in params]
    if shadowed:
        raise ToolError(
            "--param " + ", ".join(shadowed) + ": this tool derives "
            + ("that value" if len(shadowed) == 1 else "those values")
            + " itself (`converter` from --converter, the rest from the manifest), "
            "and a --param of the same name would be hashed in its place while the "
            "run read the flag and the manifest. Pass --converter "
            f"{{{','.join(CONVERTERS)}}}; edit the manifest to change the rest.")
    # This tool reads NO --param key: everything it hashes comes from its flags and
    # the manifest. Any other key would be hashed and ignored -- two ids for one
    # computation -- so it is refused by name, before an id is computed. (Its own
    # equivalent of the SDK's `known_parameters=()`, kept so a derived name gets
    # the explanation above instead of a bare "unknown".)
    if params:
        raise ToolError(
            "--param " + ", ".join(sorted(params)) + ": tcat-ingest reads no --param key "
            "(the converter is --converter, everything else is the manifest's), so a "
            "value would be hashed and ignored. Refused rather than minting a new id for "
            "an unchanged computation.")
    out = {}
    document = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    out["converter"] = args.converter
    out["dataset_id"] = document.get("dataset_id", "unknown")
    out["source_sha256"] = sorted(
        f["sha256"] for f in document.get("files", []) if "sha256" in f)
    out["manifest"] = hashed_manifest(document)
    return out


def _ingest(ctx: RunContext) -> None:
    manifest = Path(ctx.args.manifest).resolve()
    document = json.loads(manifest.read_text(encoding="utf-8"))
    ctx.log(f"ingesting {document.get('dataset_id')} from {manifest.name}")

    _validate_or_raise(document, "dataset")
    _require_canonical(document)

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
        # location is not part of this tool's identity -- `hashed_manifest`
        # drops each entry's location and keeps its checksum, size, format and
        # the filename the location implies -- so a fetched run and a local run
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
    elif ctx.args.converter == "ir-spectra":
        _check_spectral_container(source, document, entry)
    elif ctx.args.converter == "xas":
        _check_xas_container(source, document, entry)
    shutil.copy2(source, ctx.workdir / filename_for(_ME.from_dict(entry)))
    (ctx.workdir / "dataset.json").write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8"
    )
    ctx.log(f"checksum verified; copied {source.name}")


#: The layer this tool emits, as the hub's declaration says (`output.layer`).
OUTPUT_LAYER = "canonical"


def _require_canonical(document: dict) -> None:
    """Refuse a manifest that does not describe a canonical-layer dataset.

    The document is written into the artifact as it is, and every converter here
    copies a file that is ALREADY canonical, so the layer the manifest declares
    is the layer the artifact claims. The declaration says this tool emits the
    canonical layer; a manifest that says `raw` or `derived` used to be ingested
    all the same, and the mismatch surfaced one tool later, or not at all. The
    standard's layers name the state of the container, not of the quantity: raw
    counts in a tidy file with units and uncertainty per channel ARE canonical.
    """
    layer = document.get("layer")
    if layer == OUTPUT_LAYER:
        return
    why = {
        "raw": "A raw-layer record describes an instrument file as produced; it stays in "
               "the data spoke. If the file is already tidy, with units and uncertainty "
               "declared per channel, it is canonical (raw QUANTITIES live in the canonical "
               "layer): say so in the manifest.",
        "derived": "A derived dataset is regenerable by a tool from canonical data and a "
                   "recorded chain; it is minted by that tool, not ingested.",
    }.get(layer, "")
    raise ToolError(
        f"{document.get('dataset_id')}: layer is {layer!r}, and this tool emits the "
        f"{OUTPUT_LAYER} layer by copying a file that is already canonical. {why}".rstrip())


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


#: The spectral container's layout, as `tcat_spectra.container` writes it: one
#: Zarr (format 3) group in one ZIP file, its root attribute
#: `tcat_spectra_layout` naming the layout version, and these arrays with these
#: ranks. Repeated here rather than imported, on purpose: importing the
#: spectroscopy library would fold its whole source into this tool's identity
#: (a band-fitting fix would re-mint every mass-spectrometer ingest) and would
#: make numpy and zarr install requirements of a tool that must install on a
#: bare machine. Zarr metadata is JSON and a ZIP is in the standard library, so
#: the structure can be read without either. A test writes a container with the
#: library, where it is installed, and holds these constants to it.
SPECTRA_LAYOUT = 1
SPECTRA_ARRAYS = {"values": 2, "wavenumber_cm-1": 1, "frame": 1}


def _check_spectral_container(source: Path, document: dict, entry: dict) -> None:
    """What the `ir-spectra` pass-through checks beyond the checksum.

    The file is a readable ZIP whose members pass their CRCs; it holds one Zarr
    group of the known layout; the spectra, their axis and the frame index are
    there with shapes that agree with each other; every channel the dataset
    declares is an array in the group; and the shape and quantity the dataset
    declares are the ones the container carries. Each refusal names the field.

    What it does NOT check: the chunk payloads are not decoded -- that takes the
    Zarr reader, which this tool does not depend on. Their bytes are covered by
    the manifest's checksum and the ZIP's own CRCs, so a container that passes
    here and fails to decode was written wrong, not damaged in transit.
    """
    import zipfile

    def refuse(what: str) -> ToolError:
        return ToolError(
            f"{source.name}: {what}\nThe `ir-spectra` converter copies a spectral "
            "container that is already canonical (the layout tcat-spectra writes); "
            "it does not convert an instrument export. Convert in the data spoke "
            "first, or fix the manifest.")

    if entry.get("format") != "zarr":
        raise refuse(f"files[0].format is {entry.get('format')!r}; the `ir-spectra` "
                     "converter takes a Zarr container, which a manifest declares "
                     "as format `zarr`.")
    if not zipfile.is_zipfile(source):
        raise refuse("not a ZIP file; the container is one Zarr group in one ZIP.")
    with zipfile.ZipFile(source) as zf:
        damaged = zf.testzip()
        if damaged is not None:
            raise refuse(f"member {damaged!r} fails its CRC.")
        members = set(zf.namelist())

        def metadata(name: str) -> dict:
            member = f"{name}/zarr.json" if name else "zarr.json"
            if member not in members:
                raise refuse(
                    f"no {member!r} member: "
                    + (f"the array `{name}` is missing." if name
                       else "not a Zarr format-3 group at the ZIP's root."))
            try:
                return json.loads(zf.read(member).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise refuse(f"{member!r} is not JSON ({exc}).") from None

        root = metadata("")
        if root.get("zarr_format") != 3 or root.get("node_type") != "group":
            raise refuse("the root `zarr.json` is not a Zarr format-3 group "
                         f"(zarr_format {root.get('zarr_format')!r}, node_type "
                         f"{root.get('node_type')!r}).")
        layout = (root.get("attributes") or {}).get("tcat_spectra_layout")
        if layout != SPECTRA_LAYOUT:
            raise refuse(f"root attribute `tcat_spectra_layout` is {layout!r}; this "
                         f"tool knows layout {SPECTRA_LAYOUT}.")

        shapes: dict[str, list] = {}
        for name, rank in SPECTRA_ARRAYS.items():
            meta = metadata(name)
            shape = meta.get("shape")
            if meta.get("node_type") != "array" or not isinstance(shape, list) \
                    or len(shape) != rank:
                raise refuse(f"`{name}` must be a rank-{rank} array; its metadata "
                             f"says node_type {meta.get('node_type')!r}, shape {shape!r}.")
            shapes[name] = shape
        n_frames, n_axis = shapes["values"]
        if shapes["frame"] != [n_frames] or shapes["wavenumber_cm-1"] != [n_axis]:
            raise refuse(
                f"`values` has shape {shapes['values']} but `frame` has "
                f"{shapes['frame']} and `wavenumber_cm-1` has "
                f"{shapes['wavenumber_cm-1']}; the spectra are [frame, wavenumber].")
        quantity = (metadata("values").get("attributes") or {}).get("quantity")
        if not isinstance(quantity, str) or not quantity:
            raise refuse("`values` carries no `quantity` attribute, so nothing says "
                         "what the spectra are.")

        channels = document.get("channels") or {}
        absent = [name for name in channels if f"{name}/zarr.json" not in members]
        if absent:
            raise refuse("the dataset declares channel(s) the container has no array "
                         f"for: {', '.join(absent)}. A Zarr dataset's channels are "
                         "keyed by array name.")
        declared = (channels.get("values") or {}).get("quantity")
        if declared is not None and declared != quantity:
            raise refuse(f"channels.values.quantity is {declared!r} but the container's "
                         f"`values` array says {quantity!r}.")
        if "shape" in entry and list(entry["shape"]) != shapes["values"]:
            raise refuse(f"files[0].shape is {list(entry['shape'])} but the container's "
                         f"`values` array has shape {shapes['values']}.")


#: The XAS sweep-stack layout this tool knows. The writer is `tcat_xafs.container`;
#: this tool does not depend on that library (installing it would pull numpy and
#: zarr into an ingest step that needs neither), so these constants are held to it
#: by the test that ingests a container the library wrote.
XAS_LAYOUT = "tcat-xafs/me-xas-sweeps/1"
XAS_ARRAYS = {"energy_eV": 1, "time_s": 2, "sweep_direction": 1, "scan_index": 1, "i0": 2}
XAS_OPTIONAL = ("it", "ir", "iff")


def _check_xas_container(source: Path, document: dict, entry: dict) -> None:
    """What the `xas` pass-through checks beyond the checksum.

    A readable ZIP whose members pass their CRCs; one Zarr format-3 group whose
    `layout` attribute is the sweep-stack layout; `energy_eV`, `time_s`, `i0`,
    `sweep_direction` and `scan_index` present with shapes that agree (every
    detector channel and the time are [sweep, energy]); every channel the dataset
    declares is an array in the group; and `files[0].shape`, if given, is the
    [sweep, energy] shape. Each refusal names the field. Chunk payloads are not
    decoded (no Zarr reader here); the checksum and the ZIP's CRCs cover them.
    """
    import zipfile

    def refuse(what: str) -> ToolError:
        return ToolError(
            f"{source.name}: {what}\nThe `xas` converter copies an XAS sweep stack that "
            "is already canonical (the layout tcat-xafs writes); it does not read a "
            "beamline export. Pack the run in the data spoke first, or fix the manifest.")

    if entry.get("format") != "zarr":
        raise refuse(f"files[0].format is {entry.get('format')!r}; the `xas` converter "
                     "takes a Zarr container, which a manifest declares as format `zarr`.")
    if not zipfile.is_zipfile(source):
        raise refuse("not a ZIP file; the container is one Zarr group in one ZIP.")
    with zipfile.ZipFile(source) as zf:
        damaged = zf.testzip()
        if damaged is not None:
            raise refuse(f"member {damaged!r} fails its CRC.")
        members = set(zf.namelist())

        def metadata(name: str) -> dict:
            member = f"{name}/zarr.json" if name else "zarr.json"
            if member not in members:
                raise refuse(f"no {member!r} member: "
                             + (f"the array `{name}` is missing." if name
                                else "not a Zarr format-3 group at the ZIP's root."))
            try:
                return json.loads(zf.read(member).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise refuse(f"{member!r} is not JSON ({exc}).") from None

        root = metadata("")
        if root.get("zarr_format") != 3 or root.get("node_type") != "group":
            raise refuse("the root `zarr.json` is not a Zarr format-3 group.")
        layout = (root.get("attributes") or {}).get("layout")
        if layout != XAS_LAYOUT:
            raise refuse(f"root attribute `layout` is {layout!r}; this tool knows {XAS_LAYOUT!r}.")

        shapes: dict[str, list] = {}
        wanted = dict(XAS_ARRAYS)
        wanted.update({c: 2 for c in XAS_OPTIONAL if f"{c}/zarr.json" in members})
        for name, rank in wanted.items():
            meta = metadata(name)
            shape = meta.get("shape")
            if meta.get("node_type") != "array" or not isinstance(shape, list) or len(shape) != rank:
                raise refuse(f"`{name}` must be a rank-{rank} array; its metadata says "
                             f"node_type {meta.get('node_type')!r}, shape {shape!r}.")
            shapes[name] = shape
        n_sweep, n_e = shapes["time_s"]
        if shapes["energy_eV"] != [n_e]:
            raise refuse(f"`time_s` has shape {shapes['time_s']} but `energy_eV` has "
                         f"{shapes['energy_eV']}; time is [sweep, energy].")
        for name in ("sweep_direction", "scan_index"):
            if shapes[name] != [n_sweep]:
                raise refuse(f"`{name}` has shape {shapes[name]}; it must be [{n_sweep}], one per sweep.")
        for name in ["i0", *[c for c in XAS_OPTIONAL if c in shapes]]:
            if shapes[name] != [n_sweep, n_e]:
                raise refuse(f"channel `{name}` has shape {shapes[name]}; every detector channel "
                             f"is [sweep, energy] = {[n_sweep, n_e]}.")

        channels = document.get("channels") or {}
        absent = [name for name in channels if f"{name}/zarr.json" not in members]
        if absent:
            raise refuse("the dataset declares channel(s) the container has no array for: "
                         f"{', '.join(absent)}. A Zarr dataset's channels are keyed by array name.")
        if "shape" in entry and list(entry["shape"]) != [n_sweep, n_e]:
            raise refuse(f"files[0].shape is {list(entry['shape'])} but the container is "
                         f"[sweep, energy] = {[n_sweep, n_e]}.")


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
    libraries=(),
    name="tcat-ingest",
    prefix="canon",
    help="Ingest a dataset's file into a canonical artifact through a declared converter, "
         "named with the REQUIRED --converter (`ms-csv`, a checksum-verified copy of one "
         "mass-spectrometer export layout; `csv`, a CSV that is already canonical; "
         "`ir-spectra`, a spectral container that is already canonical; or `xas`, an XAS "
         "sweep stack that is already canonical), verifying the "
         "manifest's checksum first. "
         "The id covers the manifest's content: every field but its free-text `notes` "
         "and each file's location.",
    run=_ingest,
    min_inputs=0,
    max_inputs=0,
    add_arguments=_ingest_arguments,
    hashed_parameters=_ingest_hashed,
    artifact_name=_ingest_name,
    default_durability="durable",
    notes="Verifies the manifest's checksum before copying; `csv` also checks the header "
          "against the declared channels, and `ir-spectra` the container's structure "
          "against the declared channels and shape.",
)


ingest_main = entry_point(INGEST)

