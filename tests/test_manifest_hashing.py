"""The artifact id covers the manifest's content.

The tool writes the manifest into the artifact as `dataset.json`, so every field
of it is output, and the contract's rule is that whatever affects the output is
hashed. Until this file existed the id covered the converter, the dataset id and
the file checksums only: a manifest whose protocol, channels or provenance had
been edited came back from the cache as the OLD record under an id that looked
right. These tests hold the rule from both sides -- what must move the id, what
must not -- and run the stale-cache scenario end to end.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tcat_data import ManifestEntry
from tcat_data.schema import CURRENT_SCHEMA_VERSION, load_schema
from tcat_tool.sdk.store import LocalStore

from tcat_ingest.cli import INGEST

EXAMPLE = Path(__file__).resolve().parents[2] / "tcat-data-standard" / "examples" / "dataset-prbs-co-ox.json"
pytestmark = pytest.mark.skipif(not EXAMPLE.exists(), reason="data-standard examples not beside this clone")

HEADER = "time_s,m28,m28_sigma,m32,m32_sigma,m44,m44_sigma\n"


def _spoke(tmp_path, name: str = "run.csv") -> tuple[Path, dict]:
    """A minimal data spoke: a marker, one CSV, one dataset document."""
    root = tmp_path / "spoke"
    (root / "raw").mkdir(parents=True, exist_ok=True)
    (root / "manifests").mkdir(exist_ok=True)
    (root / ".standard-version").write_text(CURRENT_SCHEMA_VERSION + "\n")
    (root / "raw" / name).write_text(HEADER + "0.0,1,0.1,2,0.1,3,0.1\n")
    doc = json.loads(EXAMPLE.read_text())
    doc["schema_version"] = CURRENT_SCHEMA_VERSION
    doc["files"] = [ManifestEntry.from_file(root / "raw" / name, repo_root=root).to_dict()]
    doc["notes"] = "As first written."
    path = root / "manifests" / "run.json"
    path.write_text(json.dumps(doc, indent=2))
    return path, doc


def _planned(manifest: Path, capsys, tmp_path) -> str:
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "plan-store"),
                      "--converter", "csv", "--dry-run"])
    out = capsys.readouterr().out.strip()
    assert rc == 0 and out.startswith("canon-")
    return out


def _edit_protocol(doc):
    doc["protocol"]["base_conditions"]["temperature_K"] += 10.0


def _edit_channels(doc):
    doc["channels"]["m44"]["units"] = "mA"


def _edit_provenance(doc):
    # Whichever of the two forms the example uses, say something else about
    # where the record came from.
    if isinstance(doc["provenance"], str):
        doc["provenance"] = doc["provenance"][:-6] + "0f0f0f"
    else:
        doc["provenance"]["parameters"] = {**doc["provenance"].get("parameters", {}), "edited": True}


def _edit_status(doc):
    doc["status"] = "flagged"
    doc["status_reason"] = "a valve stuck open"


def _edit_sample(doc):
    doc["sample_id"] = doc["sample_id"] + "-other"


def _edit_autonomy(doc):
    doc["autonomy_level"] = "A4" if doc["autonomy_level"] != "A4" else "A3"


def _edit_extensions(doc):
    doc["extensions"] = {**doc.get("extensions", {}), "lab_field": 1}


@pytest.mark.parametrize("edit", [_edit_protocol, _edit_channels, _edit_provenance, _edit_status,
                                  _edit_sample, _edit_autonomy, _edit_extensions],
                         ids=lambda f: f.__name__.removeprefix("_edit_"))
def test_an_edit_to_what_the_record_says_changes_the_id(tmp_path, capsys, edit):
    manifest, doc = _spoke(tmp_path)
    before = _planned(manifest, capsys, tmp_path)
    edit(doc)
    manifest.write_text(json.dumps(doc, indent=2))
    assert _planned(manifest, capsys, tmp_path) != before


def test_an_edit_to_the_free_text_notes_does_not_change_the_id(tmp_path, capsys):
    manifest, doc = _spoke(tmp_path)
    before = _planned(manifest, capsys, tmp_path)
    doc["notes"] = "A typo fixed, and a sentence added about the pretreatment."
    manifest.write_text(json.dumps(doc, indent=2))
    assert _planned(manifest, capsys, tmp_path) == before
    del doc["notes"]
    manifest.write_text(json.dumps(doc, indent=2))
    assert _planned(manifest, capsys, tmp_path) == before


def test_key_order_and_whitespace_do_not_change_the_id(tmp_path, capsys):
    manifest, doc = _spoke(tmp_path)
    before = _planned(manifest, capsys, tmp_path)

    def reverse(value):
        if isinstance(value, dict):
            return {k: reverse(value[k]) for k in reversed(list(value))}
        if isinstance(value, list):
            return [reverse(v) for v in value]     # list ORDER is content; keep it
        return value

    manifest.write_text(json.dumps(reverse(doc), separators=(",", ":")))
    assert json.loads(manifest.read_text()) == doc
    assert _planned(manifest, capsys, tmp_path) == before


def test_where_the_file_sits_does_not_change_the_id_but_what_it_is_called_does(tmp_path, capsys):
    """The location says where the bytes are; the checksum says what they are. A
    file moved to another directory is the same dataset. Its NAME inside the
    artifact follows the location, though, so a renamed file is another output."""
    manifest, doc = _spoke(tmp_path)
    before = _planned(manifest, capsys, tmp_path)
    root = manifest.parents[1]

    (root / "moved").mkdir()
    (root / "raw" / "run.csv").rename(root / "moved" / "run.csv")
    doc["files"][0]["path"] = "moved/run.csv"
    doc["files"][0]["notes"] = "Moved on a Tuesday."
    manifest.write_text(json.dumps(doc, indent=2))
    assert _planned(manifest, capsys, tmp_path) == before

    (root / "moved" / "run.csv").rename(root / "moved" / "renamed.csv")
    doc["files"][0]["path"] = "moved/renamed.csv"
    manifest.write_text(json.dumps(doc, indent=2))
    assert _planned(manifest, capsys, tmp_path) != before


def test_an_edited_manifest_is_not_served_from_the_cache(tmp_path, capsys):
    """The scenario itself: ingest, edit the protocol, ingest again. The second
    artifact must carry the second protocol -- under the old hash the cache
    returned the first artifact, old `dataset.json` and all, with no error."""
    manifest, doc = _spoke(tmp_path)
    store = tmp_path / "store"
    argv = ["--manifest", str(manifest), "--store", str(store), "--converter", "csv"]

    assert INGEST.main(argv) == 0
    first = capsys.readouterr().out.strip()
    was = doc["protocol"]["base_conditions"]["temperature_K"]

    doc["protocol"]["base_conditions"]["temperature_K"] = was + 10.0
    manifest.write_text(json.dumps(doc, indent=2))
    assert INGEST.main(argv) == 0
    captured = capsys.readouterr()
    second = captured.out.strip()

    assert "cache hit" not in captured.err
    assert second != first

    def committed(aid):
        return json.loads((LocalStore(store).get(aid) / "dataset.json").read_text())

    assert committed(second)["protocol"]["base_conditions"]["temperature_K"] == was + 10.0
    assert committed(first)["protocol"]["base_conditions"]["temperature_K"] == was

    # And the cache still works for what did not change: a third, identical call.
    assert INGEST.main(argv) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == second and "cache hit" in captured.err


def test_every_field_of_the_dataset_schema_is_hashed_unless_it_is_listed_as_prose():
    """A deny-list, so a field the standard adds later is hashed by default. Held
    against the schema: every property but the listed prose survives into the
    hashed body, and nothing is listed that the schema does not define (a
    misspelt entry would silently hash the field it meant to spare)."""
    from tcat_ingest.cli import DATASET_PROSE, ENTRY_UNHASHED, hashed_manifest

    properties = set(load_schema("dataset")["properties"])
    assert DATASET_PROSE <= properties
    assert DATASET_PROSE == {"notes"}, (
        "widening the prose list un-hashes a field: say why in cli.py and in "
        "ingest.tool.json, then change this line")
    body = hashed_manifest({name: name for name in properties})
    assert set(body) == properties - DATASET_PROSE

    entry_fields = set(load_schema("manifest-entry")["properties"])
    assert ENTRY_UNHASHED <= entry_fields
    hashed = hashed_manifest({"files": [{name: "x" for name in entry_fields}]})["files"][0]
    assert set(hashed) == (entry_fields - ENTRY_UNHASHED) | {"filename"}


@pytest.mark.parametrize("name", ["converter", "dataset_id", "source_sha256", "manifest"])
def test_a_param_that_shadows_a_derived_value_is_refused_by_name(tmp_path, capsys, name):
    """`--param converter=ir-spectra` used to be hashed in place of the flag while
    the run read the flag: the id said one converter and another one ran."""
    manifest, _ = _spoke(tmp_path)
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "store"),
                      "--converter", "csv", "--param", f"{name}=ir-spectra", "--dry-run"])
    captured = capsys.readouterr()
    assert rc == 2 and captured.out == ""
    assert f"--param {name}" in captured.err and "--converter" in captured.err


@pytest.mark.parametrize("layer", ["raw", "derived"])
def test_a_manifest_that_is_not_the_canonical_layer_is_refused_by_field(tmp_path, capsys, layer):
    """The declaration says this tool emits the canonical layer, and it writes the
    manifest as it is: a `raw` or `derived` manifest used to become a `canon-`
    artifact whose own record said otherwise. Gated: nothing reaches the store."""
    manifest, doc = _spoke(tmp_path)
    doc["layer"] = layer
    if layer == "derived":
        doc["calibration_ref"] = "art://cal-example-2026-01-01-abcdef"
    manifest.write_text(json.dumps(doc, indent=2))
    store = tmp_path / "store"
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(store), "--converter", "csv"])
    captured = capsys.readouterr()
    assert rc == 2 and captured.out == ""
    assert f"layer is {layer!r}" in captured.err and "canonical" in captured.err
    assert list(LocalStore(store).iter_ids()) == []


def test_any_param_key_is_refused_by_name_because_this_tool_reads_none(tmp_path, capsys):
    """A key outside the four derived names used to be hashed and ignored: a new id
    for an unchanged computation, every time someone mistyped a flag as a param."""
    manifest, _ = _spoke(tmp_path)
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "store"),
                      "--converter", "csv", "--param", "convertr=ms-csv", "--dry-run"])
    captured = capsys.readouterr()
    assert rc == 2 and captured.out == ""
    assert "--param convertr" in captured.err
