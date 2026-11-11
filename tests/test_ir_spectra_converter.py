"""The `ir-spectra` pass-through: a spectral container that is already canonical.

`ir-spectra` has been in the hub's `converters` registry since the IR chain
landed, and this tool did not accept it: an IR ingest went through
`--param converter=ir-spectra`, which hashed the name, ran the default
converter's code path and copied the file with nothing checked but its checksum.
Now it is an accepted value with the check a pass-through can honestly make
without the Zarr reader: the ZIP, the group's metadata, and their agreement with
what the dataset declares. Every refusal names the field, and each is tested on
whether it GATES -- nothing may reach the store.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from tcat_data import ManifestEntry
from tcat_data.schema import CURRENT_SCHEMA_VERSION
from tcat_tool.sdk.store import LocalStore

from tcat_ingest.cli import INGEST

EXAMPLE = Path(__file__).resolve().parents[2] / "tcat-data-standard" / "examples" / "dataset-prbs-co-ox.json"
pytestmark = pytest.mark.skipif(not EXAMPLE.exists(), reason="data-standard examples not beside this clone")

N_FRAMES, N_AXIS = 4, 7
EXACT = {"kind": "none", "noise_model": {"family": "exact"}}
UNKNOWN = {"kind": "none", "noise_model": {"family": "unknown"}}


def _array(shape, **attributes) -> dict:
    return {"shape": list(shape), "data_type": "float64", "zarr_format": 3, "node_type": "array",
            "attributes": attributes}


def _members() -> dict:
    """The metadata of a container in the layout tcat-spectra writes, by hand, so
    these tests need neither numpy nor zarr. Chunk payloads are opaque here, as
    they are to the tool."""
    return {
        "zarr.json": {"zarr_format": 3, "node_type": "group",
                      "attributes": {"tcat_spectra_layout": 1}},
        "values/zarr.json": _array((N_FRAMES, N_AXIS), quantity="single_beam_intensity"),
        "values/c/0/0": b"\x00" * 16,
        "wavenumber_cm-1/zarr.json": _array((N_AXIS,), units="cm-1"),
        "wavenumber_cm-1/c/0": b"\x00" * 8,
        "frame/zarr.json": _array((N_FRAMES,), quantity="frame_index"),
        "frame/c/0": b"\x00" * 8,
    }


def _write_zip(path: Path, members: dict) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, value in members.items():
            zf.writestr(name, value if isinstance(value, bytes) else json.dumps(value))


def _spoke(tmp_path, members: dict | None = None, *, raw_bytes: bytes | None = None,
           edit=None) -> Path:
    """A minimal data spoke holding one spectral container and its dataset."""
    root = tmp_path / "spoke"
    (root / "canonical").mkdir(parents=True)
    (root / "manifests").mkdir()
    (root / ".standard-version").write_text(CURRENT_SCHEMA_VERSION + "\n")
    container = root / "canonical" / "run-ir.zarr.zip"
    if raw_bytes is not None:
        container.write_bytes(raw_bytes)
    else:
        _write_zip(container, _members() if members is None else members)

    doc = json.loads(EXAMPLE.read_text())
    doc["schema_version"] = CURRENT_SCHEMA_VERSION
    doc["dataset_id"] = "run-ir"
    doc["measurement_type"] = "ir_transient"
    doc.pop("calibration_ref", None)
    doc["channels"] = {
        "values": {"units": "1", "quantity": "single_beam_intensity", "uncertainty": UNKNOWN},
        "wavenumber_cm-1": {"units": "cm-1", "quantity": "wavenumber", "uncertainty": EXACT},
        "frame": {"units": "1", "quantity": "frame_index", "uncertainty": EXACT},
    }
    doc["files"] = [ManifestEntry.from_file(container, repo_root=root, format="zarr",
                                            shape=[N_FRAMES, N_AXIS]).to_dict()]
    if edit is not None:
        edit(doc)
    path = root / "manifests" / "run-ir.json"
    path.write_text(json.dumps(doc, indent=2))
    return path


def _ingest(manifest: Path, tmp_path, capsys):
    store = tmp_path / "store"
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(store),
                      "--converter", "ir-spectra"])
    captured = capsys.readouterr()
    return rc, captured.out.strip(), captured.err, LocalStore(store)


def test_a_spectral_container_ingests_under_the_ir_spectra_converter(tmp_path, capsys):
    rc, aid, err, store = _ingest(_spoke(tmp_path), tmp_path, capsys)
    assert rc == 0, err
    artifact = store.get(aid)
    assert json.loads((artifact / "provenance.json").read_text())["parameters"]["converter"] == "ir-spectra"
    assert (artifact / "run-ir.zarr.zip").exists()


def test_a_file_that_is_not_a_container_is_refused_and_nothing_is_committed(tmp_path, capsys):
    manifest = _spoke(tmp_path, raw_bytes=b"wavenumber,intensity\n2000,0.5\n")
    rc, out, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 2 and out == ""
    assert "run-ir.zarr.zip" in err and "not a ZIP file" in err
    assert list(store.iter_ids()) == []


def _without(*names):
    def build():
        members = _members()
        for name in names:
            del members[name]
        return members
    return build


def _with(name, **changes):
    def build():
        members = _members()
        members[name] = {**members[name], **changes}
        return members
    return build


def _declare(**changes):
    def edit(doc):
        for dotted, value in changes.items():
            target = doc
            *parents, last = dotted.split("__")
            for key in parents:
                target = target[int(key)] if key.isdigit() else target[key]
            target[last] = value
    return edit


@pytest.mark.parametrize("members, edit, named", [
    (_without("frame/zarr.json", "frame/c/0"), None, ["frame", "missing"]),
    (_without("zarr.json"), None, ["zarr.json", "root"]),
    (_with("zarr.json", attributes={"tcat_spectra_layout": 2}), None, ["tcat_spectra_layout", "2"]),
    (_with("zarr.json", node_type="array"), None, ["root", "group"]),
    (_with("values/zarr.json", shape=[N_FRAMES * N_AXIS]), None, ["values", "rank-2"]),
    (_with("frame/zarr.json", shape=[N_FRAMES + 1]), None, ["frame", str([N_FRAMES + 1])]),
    (_with("values/zarr.json", attributes={}), None, ["values", "quantity"]),
    (None, _declare(files__0__shape=[N_FRAMES, N_AXIS + 1]),
     ["files[0].shape", str([N_FRAMES, N_AXIS + 1]), str([N_FRAMES, N_AXIS])]),
    (None, _declare(channels__values__quantity="absorbance"),
     ["channels.values.quantity", "absorbance", "single_beam_intensity"]),
    (None, _declare(channels__reference_intensity={"units": "1", "quantity": "single_beam_intensity",
                                                   "uncertainty": UNKNOWN}),
     ["reference_intensity", "no array"]),
], ids=["an-array-is-missing", "no-root-metadata", "an-unknown-layout", "the-root-is-not-a-group",
        "the-spectra-are-not-2d", "frame-disagrees-with-the-spectra", "the-spectra-name-no-quantity",
        "the-declared-shape-is-not-the-containers", "the-declared-quantity-is-not-the-containers",
        "a-declared-channel-has-no-array"])
def test_a_container_that_is_not_what_the_dataset_declares_is_refused_by_name(
        tmp_path, capsys, members, edit, named):
    manifest = _spoke(tmp_path, members() if members else None, edit=edit)
    rc, out, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 2 and out == "", err
    for text in named:
        assert text in err, (text, err)
    assert list(store.iter_ids()) == [], "a refused container reached the store"


def test_a_csv_declared_as_the_file_format_is_refused_by_field(tmp_path, capsys):
    manifest = _spoke(tmp_path, edit=_declare(files__0__format="csv"))
    rc, out, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 2 and out == ""
    assert "files[0].format" in err and "'csv'" in err
    assert list(store.iter_ids()) == []


def test_a_damaged_member_is_refused(tmp_path, capsys):
    """A flipped byte inside a member: the ZIP's own CRC catches what a manifest
    written AFTER the damage would not."""
    manifest = _spoke(tmp_path)
    container = manifest.parents[1] / "canonical" / "run-ir.zarr.zip"
    data = bytearray(container.read_bytes())
    at = data.index(b"single_beam_intensity")
    data[at] ^= 0x01
    container.write_bytes(bytes(data))
    doc = json.loads(manifest.read_text())
    doc["files"] = [ManifestEntry.from_file(container, repo_root=manifest.parents[1], format="zarr",
                                            shape=[N_FRAMES, N_AXIS]).to_dict()]
    manifest.write_text(json.dumps(doc, indent=2))
    rc, out, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 2 and out == ""
    assert "CRC" in err and "values/zarr.json" in err
    assert list(store.iter_ids()) == []


def test_the_layout_this_tool_checks_is_the_one_the_spectroscopy_library_writes(tmp_path, capsys):
    """The array names and the layout number are repeated in this tool rather than
    imported (importing the library would fold it into every ingest's identity).
    Where the library and its reader are installed, a container it writes must
    pass, and the repeated constants must be its own."""
    np = pytest.importorskip("numpy")
    pytest.importorskip("zarr")
    container_mod = pytest.importorskip("tcat_spectra.container")
    from tcat_ingest.cli import SPECTRA_ARRAYS

    assert set(SPECTRA_ARRAYS) == {container_mod.VALUES_NAME, container_mod.AXIS_NAME,
                                   container_mod.FRAME_NAME}

    manifest = _spoke(tmp_path)
    root = manifest.parents[1]
    container = root / "canonical" / "run-ir.zarr.zip"
    container.unlink()
    arrays = container_mod.SpectralArrays(
        wavenumber=np.linspace(2200.0, 1900.0, N_AXIS),
        values=np.linspace(0.5, 1.0, N_FRAMES * N_AXIS).reshape(N_FRAMES, N_AXIS),
        quantity="single_beam_intensity", reference=np.ones(N_AXIS))
    container_mod.write_spectra(container, arrays)
    doc = json.loads(manifest.read_text())
    doc["channels"] = container_mod.channel_documents(arrays)
    doc["files"] = [ManifestEntry.from_file(container, repo_root=root, format="zarr",
                                            shape=list(arrays.shape)).to_dict()]
    manifest.write_text(json.dumps(doc, indent=2))

    rc, aid, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 0, err
    read_back = container_mod.read_spectra(store.get(aid) / "run-ir.zarr.zip")
    assert read_back.shape == (N_FRAMES, N_AXIS)
