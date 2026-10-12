"""The `csv` pass-through (contract 0.7.0, tcat-ingest#9).

A potentiostat CSV used to be ingested under `converter=ms-csv`: false
provenance hashed into the id. `csv` names what happened, and makes the one
check a pass-through can: the header carries every declared channel column.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tcat_data import ManifestEntry
from tcat_data.schema import CURRENT_SCHEMA_VERSION

from tcat_ingest.cli import CONVERTER, INGEST, _ingest_hashed

EXAMPLE = Path(__file__).resolve().parents[2] / "tcat-data-standard" / "examples" / "dataset-prbs-co-ox.json"
pytestmark = pytest.mark.skipif(not EXAMPLE.exists(), reason="data-standard examples not beside this clone")


def _repo(tmp_path, csv_text: str) -> Path:
    """A minimal data spoke: a marker, one raw CSV, one dataset document."""
    root = tmp_path / "spoke"
    (root / "raw").mkdir(parents=True)
    (root / "manifests").mkdir()
    (root / ".standard-version").write_text(CURRENT_SCHEMA_VERSION + "\n")
    (root / "raw" / "echem.csv").write_text(csv_text)
    doc = json.loads(EXAMPLE.read_text())
    doc["schema_version"] = CURRENT_SCHEMA_VERSION
    doc["files"] = [ManifestEntry.from_file(root / "raw" / "echem.csv", repo_root=root).to_dict()]
    path = root / "manifests" / "echem.json"
    path.write_text(json.dumps(doc, indent=2))
    return path


HEADER = "time_s,m28,m28_sigma,m32,m32_sigma,m44,m44_sigma\n"


def test_a_canonical_csv_ingests_under_the_csv_converter(tmp_path, capsys):
    manifest = _repo(tmp_path, HEADER + "0.0,1,0.1,2,0.1,3,0.1\n")
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "store"),
                      "--converter", "csv"])
    aid = capsys.readouterr().out.strip()
    assert rc == 0 and aid.startswith("canon-")
    from tcat_tool.sdk.store import LocalStore

    record = json.loads((LocalStore(tmp_path / "store").get(aid) / "provenance.json").read_text())
    assert record["parameters"]["converter"] == "csv"


def test_a_header_missing_a_declared_column_is_refused_by_name(tmp_path, capsys):
    manifest = _repo(tmp_path, "time_s,m28,m28_sigma,m32,m32_sigma,m44\n0.0,1,0.1,2,0.1,3\n")
    rc = INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "store"),
                      "--converter", "csv"])
    err = capsys.readouterr().err
    assert rc == 2 and "m44_sigma" in err and "header lacks" in err


def test_ms_csv_stays_the_default_so_existing_ids_are_unchanged(tmp_path):
    """The converter is hashed; a changed default would re-mint every ingest."""
    assert CONVERTER == "ms-csv"
    manifest = _repo(tmp_path, HEADER)

    from types import SimpleNamespace

    hashed = _ingest_hashed(SimpleNamespace(manifest=str(manifest), converter=CONVERTER), {})
    assert hashed["converter"] == "ms-csv" and hashed["source_sha256"]


def test_an_unknown_converter_is_refused_at_the_parser(tmp_path):
    manifest = _repo(tmp_path, HEADER)
    with pytest.raises(SystemExit):
        INGEST.main(["--manifest", str(manifest), "--store", str(tmp_path / "store"),
                     "--converter", "xas"])
