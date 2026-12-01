# autopkg-linux

Experiments in running AutoPkg on Linux. See `ANALYSIS.md` for the research and plan.

## Phase 1 status
- `linuxpkgtools/`: stdlib-only xar reader (checksum-verified), cpio (odc/newc) extractor, payload
  unwrapping (gzip/bzip2/xz/pbzx/bare), and `expand_flat_pkg` (pkgutil --expand / xar -x equivalent).
  Extraction refuses path traversal, refuses writing through symlinks, drops setuid/setgid.
- `patches/0001-linux-flatpkg-payload.patch`: makes the real `FlatPkgUnpacker` and `PkgPayloadUnpacker`
  use `linuxpkgtools` when not on macOS. Apply inside a checkout of autopkg/autopkg (`git apply`).
- Not done: `PkgExtractor` (bundle .pkg + Archive.pax.gz), `Unarchiver` (ditto), DMG mounting,
  Apple Archive (AA01) payloads (raises a clear error), pkg creation, signature verification.

## Tests
    python3 -m unittest discover -s tests          # unit tests, stdlib only
    .venv/bin/python tests/e2e_processors.py        # drives the real patched processors
        (venv needs: appdirs pyyaml packaging certifi requests lxml; src/ = autopkg clone)
Tests use synthetic archives built in Python. They are NOT yet validated against real
Apple-produced pkgs or against `pkgutil`'s output; that is the next step.

## Status (2026-11-29)
Works on Linux with the patch in `patches/0001-linux-processors.patch` (apply inside an autopkg checkout):
`FlatPkgUnpacker`, `PkgPayloadUnpacker`, `DmgMounter` (and so every processor built on it), and
`CodeSignatureVerifier` for flat `.pkg` files.

- DMG: pure-Python UDIF (raw/zlib/bzip2 chunks) + HFS+ reader. "Mounting" = extracting to a temp dir, deleted on unmount.
  Not supported (clear errors): APFS volumes, LZFSE/ADC chunks, HFS+ transparent compression, resource forks/xattrs.
- Signature verification (pkgs and apps) is all in Rust: `rcodesign verify-strict` in the fork. `linuxpkgtools/strictverify.py` is a
  thin wrapper that runs it and parses its JSON; there is no Python or OpenSSL cryptography any more. Authority names come out in
  the same format as `pkgutil --check-signature`. Trust model and gaps: `rcodesign-fork/FORK-NOTES.md`.
- `.app` signature verification: via the `rcodesign verify-strict` fork in `rcodesign-fork/` (local git repo, branch `verify-strict`,
  git-ignored here; see its `FORK-NOTES.md`). `CodeSignatureVerifier` uses it off-macOS for both pkgs and apps.
  Build: `cargo build --release -p apple-codesign`, then `export AUTOPKG_RCODESIGN=<target>/release/rcodesign`.
- NOT supported: `.mpkg`/`.xip`, pkg creation
  (`PkgCreator`, `FlatPkgPacker`), `PkgExtractor`, `Unarchiver`, Munki processors.

Setup: build the fork (`cargo build --release -p apple-codesign` in `rcodesign-fork/`) and `export AUTOPKG_RCODESIGN=<target>/release/rcodesign`.
`tools/fetch-rcodesign.sh` fetches *stock* rcodesign 0.29.0, which lacks `verify-strict`; the wrapper detects that and fails closed.

## Real-recipe results (recipes from github.com/autopkg/recipes, unmodified)
| Recipe | Result |
|---|---|
| `GoogleChromePkg.pkg` | PASS end to end incl. signature verification (authority chain matched the recipe's pinned names), version 158.0.8127.89 |
| `GoogleEarth.pkg` | PASS end to end: DMG extracted, pkg signature verified, expanded, version 7.3.7.1327 |
| `AdobeReader.pkg` | DMG + download pass; fails in its custom `AdobeReaderRepackager`, which calls `pkgutil --flatten` (needs pkg creation) |

Negative checks: wrong `expected_authority_names` and missing names are rejected; tampered TOC checksum, TOC, signature
bytes, a wrong root, and an unsigned pkg are rejected by `tests/test_pkgsig.py`.

Bugs that real data exposed and my synthetic fixtures had hidden:
1. pbzx chunk header is (uncompressed_size, compressed_length), not a flag bit.
2. `pkgutil --expand` leaves Payload/Scripts as files and wipes its destination (`full=True` gives `--expand-full`).
3. OpenSSL rejects Apple's critical custom certificate extensions unless `-ignore_critical` is used.

## rcodesign fork results (2026-11-29)
Real apps verified OK (outside autopkg): Google Chrome (342 files, 17 nested), Google Earth Pro (365 / 41), Firefox 161 (89 / 23),
VS Code (3537 files / 9 nested; 650 MB zip). Tamper suite (`rcodesign-fork/apple-codesign/tests-extra/negative_tests.py`, 21 tests:
flipped code in main/nested binaries, modified/removed/added files incl. inside nested bundles, edited Info.plist/CodeResources,
swapped nested binary, unsigned junk, symlink swap, corrupted CMS, expired/future time, wrong team/identifier, unsupported
requirement syntax, self-signed re-sign, ad-hoc) all rejected on Firefox; Chrome and VS Code 20/21 with the 21st also rejected
(only my expected-message text was too narrow, since fixed). Stock `rcodesign verify` accepts a binary whose CodeDirectory
identifier was edited; `verify-strict` rejects it.
Further real-data bug: DMG reader lacked LZMA chunks (Firefox); added.

## Rust consolidation (2026-11-29)
pkg verification moved from Python+OpenSSL into the fork (`verify_pkg.rs`, shared `trust.rs`); `pkgsig.py`, `appsig.py`, the bundled
root PEM and their tests are gone. Same real recipes pass (Chrome, Google Earth) with the Rust path. Pkg tamper suite
(`negative_pkg_tests.py`, 10 tests on Google Earth's pkg): flipped TOC checksum / TOC / payload, ~490 bit flips across the signing
certificate and signer info, truncation, expired/not-yet-valid, requirement misuse, self-signed re-sign, unsigned xar. All rejected
except a handful of encoding-only bytes listed in FORK-NOTES. Still Python (by design): xar/cpio/pbzx/DMG/HFS+ extraction.
The pkg RSA signature is now verified too (it is Apple's standard form with the checksum as the digest; upstream's checker double-hashes it).

## DMGs (2026-11-29)
`linuxpkgtools/dmgcache.py` extracts each DMG once per process, and only the in-image paths recipes ask for (they are learned from
`parsePathForDMG()` and extended on demand by `path_in_mount()`; processors that use a mount point directly get a full extraction).
Case-insensitive globbing (`linuxpkgtools/pathutil.py`) stands in for macOS's case-insensitive volumes. LZFSE works through the optional
`lzfse` wheel (Notion's 491 MB image: 202 MB/s). Rust was not needed for speed. APFS images still fail with a clear message.

## CI
`.github/workflows/recipes-linux.yml` builds the rcodesign fork, applies `patches/0001-linux-processors.patch` to a pinned autopkg,
and runs the pinned `autopkg/recipes` on `ubuntu-24.04` (PR/push: smoke subset from `ci/smoke.txt`; nightly/manual: everything, in 4 shards).
`ci/recipes.py` classifies each recipe as pass / unsupported / network / fail and compares with `ci/expected.json`; only a recipe
that is expected to pass and no longer does fails the job. The workflow itself has not been run on GitHub (it is validated as YAML and
its script runs locally); the first run may need small fixes.

## Building packages on Linux (2026-11-29)
`linuxpkgtools/pkgbuild.py` (+ `bom.py`, `xarwrite.py`) is the stand-in for `autopkgserver` + `pkgbuild` + `pkgutil --flatten`:
`PkgCreator`, `AppPkgCreator` and `FlatPkgPacker` build unsigned flat component packages in-process (no root: ownership is
recorded in the archive, never applied). Real recipes that build installers now pass unmodified: `Firefox.pkg`, `GoogleChrome.pkg`,
`Handbrake.pkg`, `Dropbox.pkg`.

How it was checked, and what was NOT:
- Rebuilding Chrome's package from its own extracted payload reproduces Apple's BOM exactly (745 paths: types, modes, owners, sizes,
  link targets and checksums; only the root directory entry differs) and a PackageInfo with the same elements and attributes.
- BOM checksums are POSIX `cksum`, not zlib CRC-32 (found by comparing with Apple's data; rcodesign's own BOM builder uses zlib CRC
  and a different variable-name encoding, so it was not trusted). Independent oracle in tests: coreutils `cksum`.
- Independent readers accept the output: rcodesign's xar reader (TOC checksum verifies) and its BOM reader (`odumpbom`); the payload
  round-trips byte for byte; an app extracted from our Firefox package still passes `verify-strict`.
- Checked on a real Mac (GitHub `macos-15` runner, `ci/mac_validate.sh`): packages built on Linux for Firefox, Chrome and Handbrake are
  accepted by `pkgutil --expand-full`, `lsbom` (all paths listed) and `installer`, and `codesign --verify --deep --strict` passes on the
  installed apps. The first run found two BOM bugs (missing free-block list; Paths tree not ordered by parent/name) that only Apple's
  parser noticed; both are fixed. Not checked: Gatekeeper/notarization of the package itself (we do not sign built packages).
- Unsupported pkgbuild arguments are refused, not ignored (`--filter`, `--install-location`, `--min-os-version`, `--compression` work).
  Paths with no `chown` entry default to root:wheel. Packages are unsigned (sign with `rcodesign sign` if needed).
- Still macOS-only: Munki processors, `Installer`, `DmgCreator`, recipes whose custom processors call `/usr/sbin/pkgutil` themselves
  (Adobe Reader), and apps that carry xattr-signed "generic code" (VLC): `verify-strict` reports that precisely instead of passing it.

## Munki recipes (`.munki`) on Linux

The Munki processors need two external tools, and the Munki processors themselves are stock AutoPkg. Munki 7 is Swift, but on `main`
only `makecatalogs` builds for Linux (`Package.swift` excludes `makepkginfo`, which calls `/usr/sbin/pkgutil` and `/usr/bin/hdiutil`), so:

* **`makepkginfo`: the Swift port in the fork** (`discentem/munki`, branch `linux-makepkginfo`, a stack of small PRs meant for upstream):
  `MUNKI_TOOL=makepkginfo swift build -c release` builds it on Linux, and AutoPkg runs it at `/usr/local/munki/makepkginfo` like the
  real one. It reads flat packages (xar with zlib/bzip2/xz members) and disk images (UDIF/HFS+) in Swift, with no `pkgutil`/`hdiutil`.
  This repo used to carry a Python reimplementation; it was removed after the Swift tool produced identical pkginfo on all 39 light
  and 12 Microsoft `.munki` recipes, and after a real macOS + Munki 7.4.2 run matched the Linux run on all 39 (`ci/compare_runs.py`).
* **`makecatalogs`: Munki's own Linux build**, the `makecatalogs_for_linux.zip` asset of Munki's releases, installed at
  `/usr/local/munki/makecatalogs`. `MakeCatalogs.munki` then runs unmodified. CI runs it on every `.munki` repo it produced and
  fails if the catalog does not list the imported item.
* `MunkiPkginfoMerger`, `MunkiOptionalReceiptEditor` and `MunkiCatalogBuilder` were pure Python (or no-ops) and were wrongly listed
  as unsupported; `MunkiSetDefaultCatalog` has no macOS preferences to read and keeps the pkginfo's catalogs.

`ci/compare_runs.py` compares a macOS run with a Linux run recipe by recipe (status, download hashes, pkginfo), and
`ci/compare_tools.py` compares two `makepkginfo` executables on the same inputs (the `munki-swift-macos` job).

## Performance (measured)

Most of the time in these tools is decompression, which Python already does in C (`lzma`, `bz2`, `zlib`); a Rust or Swift
rewrite cannot remove it (expanding Chrome's 266 MB pkg: 28.6 s of 32.4 s was inside the C LZMA decoder). What helped:

* pbzx payload chunks and DMG chunks are independent, and those modules release the interpreter lock, so they are decoded on a
  thread pool (`linuxpkgtools/_parallel.py`; `LINUXPKGTOOLS_THREADS=1` turns it off, the default is min(8, CPUs)). Chrome pkg expand: 34.8 s -> 8.0 s.
* DMG files are written in the order their data sits in the image, not in catalog order (which decoded VLC's chunks 2.2 times each),
  with the next chunks decoded ahead. Firefox full extract 10.9 s -> 2.5 s; VLC 30.9 s -> 8.1 s. Output is byte-identical at any thread count (tests).
* `makepkginfo` reads one Info.plist from a drag-and-drop app instead of extracting the whole app (580 MB: 20 s -> 0.9 s).
