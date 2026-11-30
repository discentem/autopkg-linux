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

## Real-recipe results (2026-11-29, recipes from github.com/autopkg/recipes)
| Recipe | Result |
|---|---|
| `GoogleChromePkg.pkg` | PASS end to end via the real `autopkg run`: downloaded the 279 MB pkg, FlatPkgUnpacker, PkgPayloadUnpacker (pbzx), PlistReader (version 158.0.8127.89), PkgCopier, PathDeleter. ~14 s. |
| `GoogleEarth.pkg` | Blocked: pkg is inside a DMG (`hdiutil`). |
| `AdobeReader.pkg` | Blocked: DMG (`hdiutil`). |
| any recipe with `CodeSignatureVerifier` | Blocked: the processor refuses off-macOS. For the Chrome run I used a *test-only copy* of the download recipe with the verifier removed (`work/testrecipes`, git-ignored). That means the pkg's signature was NOT checked. |

Bugs the real pkg exposed that the synthetic tests missed (my fixtures encoded my own wrong assumptions):
1. pbzx chunk header is (uncompressed_size, compressed_length), not a flag bit. Fixed.
2. `pkgutil --expand` leaves Payload/Scripts as files and wipes the destination; I had expanded them to directories. Fixed (`full=True` gives `--expand-full` behaviour).
