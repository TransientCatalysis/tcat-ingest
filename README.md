# tcat-ingest

tcat-ingest: convert an instrument-native file into a canonical-layer artifact, validated against the data standard.

A **tool spoke**: one CLI, `tcat-ingest`, implementing the declared tool `tcat-ingest` in [`tcat-tool-standard`](https://github.com/TransientCatalysis/tcat-tool-standard). Its identity is `tcat-ingest@<version>+<digest8>` -- the contract version plus a digest of this package's source and its declared libraries -- and `tcat-ingest --version` prints it, which is what a campaign record pins.

## Install

```bash
pip install "git+https://github.com/TransientCatalysis/tcat-data-standard.git@main"
pip install "git+https://github.com/TransientCatalysis/tcat-tool-standard.git@main"   # private: token
pip install -e ".[fit,dev]"
```

```bash
tcat-ingest --version
tcat-conform tcat-ingest --as tcat-ingest   # the gate
```

## What the id covers

The tool writes the manifest into the artifact as `dataset.json`, so the artifact id covers
the manifest's content: edit the protocol, the channels, the provenance or any other field
and the next ingest mints a new id (and everything computed from the old one is, correctly,
stale). Two things are left out on purpose, by a deny-list in `cli.py`:

- the free-text `notes` (of the dataset and of a file entry) -- prose for a reader, which no
  tool computes from. The artifact keeps the notes of the first ingest; the data spoke's
  record is the authority for prose;
- where a file sits (`path`, `url`, `lfs_oid`, `uri`) -- the checksum says what the bytes
  are, so a file moved to a host is the same dataset. Its name inside the artifact is hashed.

Key order and whitespace never matter. `tcat-ingest --dry-run` prints the id a manifest
would mint without writing anything.

## Converters

`--converter` is required: there is no default, because the converter is the claim the
artifact makes about how its bytes were checked. It takes a name from the hub's
`converters` registry, and the name is hashed.
Each is a verified copy; they differ in what they check after the checksum:

| converter | for | checked before copying |
|---|---|---|
| `ms-csv` | one mass-spectrometer export layout: a CSV with a time column per species | the checksum (a verified copy; nothing is converted) |
| `csv` | a CSV that is already canonical | the header carries every declared channel column |
| `ir-spectra` | a spectral container that is already canonical (one Zarr group in one ZIP, the layout `tcat-spectra` writes) | the ZIP's CRCs; the group and array metadata; every declared channel is an array; the declared shape and quantity are the container's |
| `xas` | an XAS sweep stack that is already canonical (one Zarr group in one ZIP, the layout `tcat-xafs` writes: detector channels and a time per point, [sweep, energy]) | the ZIP's CRCs; the `layout` attribute; energy, time, i0 and every detector channel present with agreeing shapes; every declared channel is an array; the declared shape is [sweep, energy] |

Every converter copies a file that is already canonical, so the manifest must describe a
canonical-layer dataset: `layer: raw` or `layer: derived` is refused by field. Raw
*quantities* (counts, single-beam intensities) in a tidy file with units and uncertainty per
channel are the canonical layer; a raw-layer record describes an instrument file that stays
in the data spoke.

`ir-spectra` and `xas` read the container's metadata with the standard library, so this tool needs
neither numpy nor zarr; it does not decode the chunk payloads.

## Where it came from

Extracted on 2026-09-09, with its history (`git filter-repo`, so `git log --follow` reaches
the commits that wrote each module under `tcat_coox/`), from the CO-oxidation campaign
repository it was developed in. That campaign is private; the measurements that shaped this
code stay with it.

## Contract

`tcat-tool-standard/CONTRACT.md` is normative. Versioning: the `version` in `pyproject.toml` and
`src/tcat_ingest/__init__.py` is the **contract** version -- bump it only when the invocable
surface changes; a code change re-hashes on its own through the digest. Re-run
`tcat-spoke fingerprint` in any commit touching `src/`.

MIT. Copyright (c) 2026 A. J. Medford and the TransientCatalysis collaboration.
