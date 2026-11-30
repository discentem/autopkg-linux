# autopkg-linux

Experiments in running AutoPkg on Linux. See `ANALYSIS.md` for the research and plan.

## Phase 1 status
- `pkgtools/`: stdlib-only xar reader (checksum-verified), cpio (odc/newc) extractor, payload
  unwrapping (gzip/bzip2/xz/pbzx/bare), and `expand_flat_pkg` (pkgutil --expand / xar -x equivalent).
  Extraction refuses path traversal, refuses writing through symlinks, drops setuid/setgid.
- `patches/0001-linux-flatpkg-payload.patch`: makes the real `FlatPkgUnpacker` and `PkgPayloadUnpacker`
  use `pkgtools` when not on macOS. Apply inside a checkout of autopkg/autopkg (`git apply`).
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
- Signature verification (pkgs and apps) is all in Rust: `rcodesign verify-strict` in the fork. `pkgtools/strictverify.py` is a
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
