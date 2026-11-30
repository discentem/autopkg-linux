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
