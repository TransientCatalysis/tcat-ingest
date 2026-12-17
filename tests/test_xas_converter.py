"""The `xas` pass-through: an XAS sweep stack that is already canonical.

`xas` has been DECLARED in the hub's `converters` registry since the first pass, blocked on
"beamline assignment, a sample export, the raw form, and retain-versus-link". A V K-edge
fly-scan beamtime answered all four: a fly-scan beamline, per-scan `.dat` files packed by
the data spoke into the `tcat-xas` sweep stack, retained on the project's data platform. Like `ir-spectra`, the
check is what a pass-through can honestly make without a Zarr reader; every refusal names the
field and is tested on whether it GATES.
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

N_SWEEP, N_E = 3, 5
EXACT = {"kind": "none", "noise_model": {"family": "exact"}}
COUNTING = {"kind": "none", "noise_model": {"family": "unknown"}}


def _array(shape) -> dict:
    return {"shape": list(shape), "data_type": "float32", "zarr_format": 3, "node_type": "array",
            "attributes": {}}


def _members() -> dict:
    return {
        "zarr.json": {"zarr_format": 3, "node_type": "group",
                      "attributes": {"layout": "tcat-xafs/me-xas-sweeps/1", "element": "V"}},
        "energy_eV/zarr.json": _array((N_E,)), "energy_eV/c/0": b"\x00" * 8,
        "time_s/zarr.json": _array((N_SWEEP, N_E)), "time_s/c/0/0": b"\x00" * 8,
        "i0/zarr.json": _array((N_SWEEP, N_E)), "i0/c/0/0": b"\x00" * 8,
        "iff/zarr.json": _array((N_SWEEP, N_E)), "iff/c/0/0": b"\x00" * 8,
        "sweep_direction/zarr.json": _array((N_SWEEP,)), "sweep_direction/c/0": b"\x00" * 8,
        "scan_index/zarr.json": _array((N_SWEEP,)), "scan_index/c/0": b"\x00" * 8,
    }


def _write_zip(path: Path, members: dict) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, value in members.items():
            zf.writestr(name, value if isinstance(value, bytes) else json.dumps(value))


def _channels() -> dict:
    return {
        "energy_eV": {"units": "eV", "quantity": "photon_energy", "uncertainty": EXACT},
        "time_s": {"units": "s", "quantity": "time", "uncertainty": EXACT},
        "i0": {"units": "V", "quantity": "incident_intensity", "uncertainty": COUNTING},
        "iff": {"units": "V", "quantity": "fluorescence_intensity", "uncertainty": COUNTING},
    }


def _spoke(tmp_path, members: dict | None = None, *, edit=None, writer=None) -> Path:
    root = tmp_path / "spoke"
    (root / "canonical").mkdir(parents=True)
    (root / "manifests").mkdir()
    (root / ".standard-version").write_text(CURRENT_SCHEMA_VERSION + "\n")
    container = root / "canonical" / "run-xas.zarr.zip"
    shape = [N_SWEEP, N_E]
    if writer is not None:
        shape = writer(container)
    else:
        _write_zip(container, _members() if members is None else members)
    doc = json.loads(EXAMPLE.read_text())
    doc["schema_version"] = CURRENT_SCHEMA_VERSION
    doc["dataset_id"] = "run-xas"
    doc["measurement_type"] = "xas_mes"
    doc.pop("calibration_ref", None)
    doc["channels"] = _channels()
    doc["files"] = [ManifestEntry.from_file(container, repo_root=root, format="zarr",
                                            shape=shape).to_dict()]
    if edit is not None:
        edit(doc)
    path = root / "manifests" / "run-xas.json"
    path.write_text(json.dumps(doc, indent=2))
    return path


def _ingest(manifest: Path, tmp_path, capsys):
    store = tmp_path / "store"
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(store), "--converter", "xas"])
    captured = capsys.readouterr()
    return rc, captured.out.strip(), captured.err, LocalStore(store)


def test_a_sweep_stack_ingests_under_the_xas_converter(tmp_path, capsys):
    rc, aid, err, store = _ingest(_spoke(tmp_path), tmp_path, capsys)
    assert rc == 0, err
    artifact = store.get(aid)
    assert json.loads((artifact / "provenance.json").read_text())["parameters"]["converter"] == "xas"
    assert (artifact / "run-xas.zarr.zip").exists()


def _without(*names):
    def build():
        m = _members()
        for n in names:
            del m[n]
        return m
    return build


def _with(name, **changes):
    def build():
        m = _members()
        m[name] = {**m[name], **changes}
        return m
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
    (_without("time_s/zarr.json", "time_s/c/0/0"), None, ["time_s", "missing"]),
    (_with("zarr.json", attributes={"layout": "tcat-spectra/1"}), None, ["layout", "tcat-spectra/1"]),
    (_with("time_s/zarr.json", shape=[N_SWEEP]), None, ["time_s", "rank-2"]),
    (_with("energy_eV/zarr.json", shape=[N_E + 1]), None, ["energy_eV", str([N_E + 1])]),
    (_with("scan_index/zarr.json", shape=[N_SWEEP + 2]), None, ["scan_index", "one per sweep"]),
    (_with("iff/zarr.json", shape=[N_SWEEP, N_E - 1]), None, ["iff", "[sweep, energy]"]),
    (None, _declare(files__0__shape=[N_SWEEP, N_E + 1]), ["files[0].shape", str([N_SWEEP, N_E])]),
    (None, _declare(channels__it={"units": "V", "quantity": "transmitted_intensity",
                                  "uncertainty": COUNTING}), ["it", "no array"]),
    (None, _declare(files__0__format="csv"), ["files[0].format", "'csv'"]),
], ids=["time-is-missing", "an-unknown-layout", "time-is-not-2d", "energy-disagrees-with-time",
        "scan-index-is-not-one-per-sweep", "a-channel-is-not-sweep-by-energy",
        "the-declared-shape-is-not-the-containers", "a-declared-channel-has-no-array",
        "the-file-is-declared-as-csv"])
def test_a_sweep_stack_that_is_not_what_the_dataset_declares_is_refused_by_name(
        tmp_path, capsys, members, edit, named):
    manifest = _spoke(tmp_path, members() if members else None, edit=edit)
    rc, out, err, store = _ingest(manifest, tmp_path, capsys)
    assert rc == 2 and out == "", err
    for text in named:
        assert text in err, (text, err)
    assert list(store.iter_ids()) == [], "a refused container reached the store"


def test_the_layout_this_tool_checks_is_the_one_the_xafs_library_writes(tmp_path, capsys):
    """The layout name and array names are repeated here rather than imported (importing
    the library would fold numpy and zarr into ingest). Where the library is installed, a
    container it writes must pass and the constants must be its own."""
    np = pytest.importorskip("numpy")
    pytest.importorskip("zarr")
    container_mod = pytest.importorskip("tcat_xafs.container")
    from tcat_ingest.cli import XAS_ARRAYS, XAS_LAYOUT, XAS_OPTIONAL

    assert XAS_LAYOUT == container_mod.LAYOUT
    assert set(container_mod.CHANNELS) == {"i0", *XAS_OPTIONAL}

    def write(path):
        st = container_mod.SweepStack(
            energy=np.linspace(5385.0, 5650.0, N_E), time=np.arange(N_SWEEP * N_E, dtype=float).reshape(N_SWEEP, N_E),
            channels={"i0": np.ones((N_SWEEP, N_E)), "iff": np.full((N_SWEEP, N_E), 0.1)},
            direction=np.ones(N_SWEEP), scan=np.arange(N_SWEEP), attrs={"element": "V"})
        container_mod.write_sweeps(path, st)
        return [N_SWEEP, N_E]

    assert set(XAS_ARRAYS) == {"energy_eV", "time_s", "sweep_direction", "scan_index", "i0"}
    rc, aid, err, store = _ingest(_spoke(tmp_path, writer=write), tmp_path, capsys)
    assert rc == 0, err
    back = container_mod.read_sweeps(store.get(aid) / "run-xas.zarr.zip")
    assert back.n_sweeps == N_SWEEP
