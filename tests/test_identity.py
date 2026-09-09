"""The tool declares every library it imports; the declaration is the identity."""

from tcat_tool.sdk.identity import import_closure

from tcat_ingest.cli import INGEST


def test_the_tool_declares_every_tcat_library_it_imports():
    measured = import_closure("tcat_ingest") - {"tcat_ingest"}
    assert measured <= set(INGEST.libraries), (
        f"imported but not declared: {sorted(measured - set(INGEST.libraries))} -- an undeclared "
        "library is a behaviour change that never reaches the artifact id")


def test_nothing_is_declared_that_is_not_imported():
    measured = import_closure("tcat_ingest") - {"tcat_ingest"}
    assert set(INGEST.libraries) <= measured, sorted(set(INGEST.libraries) - measured)


def test_the_spoke_is_this_repository():
    assert INGEST.spoke == "tcat-ingest"
