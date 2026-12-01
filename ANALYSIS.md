# Porting AutoPkg's pkgutil-dependent processors to Linux

Analysis of `autopkg/autopkg` (shallow clone in `src/`, git-ignored) as of 2026-11-29.

## 1. What actually touches macOS-only tooling

| Processor | macOS dependency | Linux difficulty | Linux replacement |
|---|---|---|---|
| `FlatPkgUnpacker` | `pkgutil --expand` (already falls back to `xar`) | Easy | `xar -x`, or pure Python xar+TOC parser. Fallback exists today, only the platform gate needs loosening. |
| `PkgPayloadUnpacker` | `ditto -x -z` (falls back to `aa`) | Easy-Med | Payload is gzip/pbzx/AppleArchive (`aa`) wrapped cpio. `zcat\|cpio`, `pbzx\|cpio`, Mozilla's `mozpack/macpkg.py`, or the Rust `pkg-extractor` crate. Apple Archive (`aa`) is the gap. |
| `PkgExtractor` | `ditto -x -z` on a Payload | Easy | Same as above. |
| `FlatPkgPacker` | `pkgutil --flatten` | Medium | `xar --compression=none` over the expanded dir, or `apepkg`/bomutils. |
| `PkgCreator`, `AppPkgCreator` | `pkgbuild`, via root `autopkgserver` over a unix socket (`/var/run/autopkgserver`) | Hard | Build Bom (`mkbom` from bomutils), cpio+gzip Payload, `PackageInfo` XML, xar. `apepkg` already does this for munki-pkg. Root daemon is unnecessary: ownership lives in the cpio/BOM metadata, so use `fakeroot`-style uid/gid rewriting. |
| `CodeSignatureVerifier` (pkg mode) | `pkgutil --check-signature` | Hard | Parse xar TOC `<signature>`, pull X.509 chain, verify RSA over the TOC checksum (what Jamf's "Reversing pkgutil" describes). Trust anchors must come from a bundled Apple root set, not the system keychain. |
| `CodeSignatureVerifier` (app mode) | `codesign --verify` | Hard | `rcodesign` (apple-codesign, Rust) can verify Mach-O/bundle signatures. Requirement-string pinning (`-R`) would need a reimplementation of the requirement language. |
| `DmgMounter` / `DmgCreator` / `InstallFromDMG` / `AppDmgVersioner` | `hdiutil` | Med / Hard | Mount: `dmg2img` + `mount -t hfsplus`, `darling-dmg` (FUSE, read-only), or 7-Zip extraction (no mount, so processors that hold a mountpoint need a temp-extract shim). APFS DMGs remain a gap. Create: only `genisoimage`-style HFS tooling. Skip. |
| `Unarchiver` | `ditto -x -k` for zip, `tar` | Easy | `zipfile`/`unzip`, `tar`. Python path already partly exists. |
| `Installer` | `installer`, root | N/A | Meaningless off macOS. |
| `Munki*` (Importer, InfoCreator, InstallsItemsCreator) | `/usr/local/munki/makepkginfo`, `munkiimport` | Medium | Munki repo is just files plus plists. `makepkginfo` is Python but imports Foundation/pyobjc; a Linux port needs a plistlib shim plus own receipts/installs logic. |
| `MunkiSetDefaultCatalog` etc. | `CFPreferences` | Easy | Config file instead. |
| `autopkglib/__init__.py` | optional `Foundation` / `CoreFoundation` | Easy | Already falls back to `plistlib`. |

Already portable (pure Python, no change): `URLDownloader(Python)`, `GitHubReleasesInfoProvider` (uses `curl`, trivial to swap), `SparkleUpdateInfoProvider`, `Versioner`, `PlistReader/Editor`, `Copier`, `FileFinder`, `FileMover`, `PathDeleter`, `Symlinker`, `StopProcessingIf`, `URLTextSearcher`, `VariableSetter`, `FindAndReplace`, `FileCreator`, `PkgRootCreator`, `PkgInfoCreator` (writes XML), `PkgCopier`.

Observation: roughly 60% of the processor set already works. Everything blocked reduces to **five** primitives:
1. xar read/write  2. pbzx/cpio/AppleArchive payload  3. BOM write  4. pkg/Mach-O signature verify  5. DMG (HFS+/APFS) read.

## 2. What exists today

- **xar** (Apple's, packaged in apt/dnf/nix): `xar -x -f x.pkg`. Solid for read and write.
- **pbzx** (NiklasRosenstein fork, also in AUR): streams pbzx payloads to cpio.
- **bomutils** (`mkbom`, `lsbom`, `ls4mkbom`): writes BOM files. Needed to produce installable pkgs.
- **apepkg** ([peetinc/ape-pkg](https://github.com/peetinc/ape-pkg)): Linux port of munki-pkg built on bomutils + xar, with signing/notarization via `rcodesign`. The closest existing project to what we want; reusable as a library for PkgCreator.
- **rcodesign / apple-codesign** (Rust): sign, notarize, verify bundles; reportedly can sign flat pkgs (I couldn't confirm verify-pkg support from search, check before relying on it).
- **pkg-extractor** (Rust crate), **mozpack/macpkg.py** (Python pbzx+xar reader in Firefox's tree): reference implementations.
- **dmg2img**, **7-Zip**, **darling-dmg** (FUSE, read-only HFS+), kernel `hfsplus`: DMG reading. APFS is not solved on mainline.
- **Jamf, "Reversing pkgutil to Verify PKGs"**: documents how pkgutil validates signatures. This is the spec for a reimplementation.
- No general open-source `pkgutil` clone found. This is a real gap and the most valuable thing to build.

## 3. XNU-on-Linux speculation

Note: I found no project named "xnulinux". The nearest real things are **Darling** (macOS userland translation, Linux kernel module hosting a modified XNU/Mach layer; active in 2026, CLI-focused, weak GUI, ARM64 in progress), and various XNU source forks (`apple-oss-distributions/xnu`, aarch64 ports). If you meant a specific repo, point me at it.

Ways it could help, from most to least realistic:

1. **Darling as a shim for Apple's own binaries.** Run `/usr/sbin/pkgutil`, `pkgbuild`, `productbuild`, `hdiutil`(?) unmodified inside a Darling prefix, with the autopkg Python side on Linux calling into `darling shell`. Blockers: those binaries are closed source and need `Installer.framework`, `PackageKit`, `Security.framework`, `DiskImages`; Darling implements only some of these. And you must supply them from a licensed macOS install, which is a redistribution problem for any shared project. `hdiutil` needs the DiskImages kext/IOKit, very unlikely to work. Best-case: pkgutil `--expand`/`--flatten`/`--check-signature`, which are mostly xar + CommonCrypto + Security trust evaluation. Trust evaluation needs `trustd` and Apple's root store, which is the long pole.
2. **Use Darling as an oracle, not a runtime.** Even if it doesn't fully work, running real `pkgutil` against our fixtures (or on a real Mac, once) gives golden outputs for differential testing of our Python reimplementation. Cheap and high value.
3. **Reimplement Security/pkg-signature logic natively** (recommended; see plan), with Darling-free dependencies.
4. **Running XNU itself (rebuilding the kernel)**: not useful here. The pkg tooling is userland; the kernel only matters for hdiutil/IOKit disk image attach, and even a Linux-hosted XNU can't mount DMGs without the disk-image driver stack. Linux loop + hfsplus is the practical substitute.
5. **Qemu/OSX-KVM or macOS-in-CI** as a remote executor: autopkg runs the Linux-portable processors locally and RPCs the five blocked primitives to a Mac builder. Not a port, but pragmatic fallback and legally clean.

## 4. Proposed plan

1. Introduce a `linuxpkgtools` backend abstraction: `NativeMac` (current), `Linux` (our code), optional `RemoteMac`/`Darling`.
2. Phase 1 (cheap, unblocks most recipes): xar read, pbzx/cpio payload, zip/tar, DMG via `7z`/`dmg2img`. Covers FlatPkgUnpacker, PkgPayloadUnpacker, PkgExtractor, Unarchiver, DmgMounter(extract mode).
3. Phase 2: pkg creation (adopt apepkg) for PkgCreator/FlatPkgPacker; drop `autopkgserver`.
4. Phase 3: `pkgutil --check-signature` reimplementation in Python (cryptography lib), tested against a corpus, using Darling or a Mac for golden outputs. Ship Apple root certs.
5. Phase 4: Munki processors against a plistlib-only `makepkginfo` shim.

Open risks: AppleArchive (`aa`) payloads on new pkgs; APFS DMGs; signature requirement-language parity; notarization staple validation.
