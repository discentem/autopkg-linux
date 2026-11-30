"""Runs the *real* patched autopkg processors against a synthetic pkg."""
import gzip, os, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__)); root = os.path.dirname(here)
sys.path[:0] = [root, here, os.path.join(root, "src/autopkg/Code")]
import fixtures as F
from autopkglib import get_processor
d = tempfile.mkdtemp()
pkg = os.path.join(d, "t.pkg")
with open(pkg, "wb") as f:
    f.write(F.xar({"App.pkg": {"PackageInfo": b"<x/>", "Payload": F.pbzx(F.payload_cpio())}}))
FlatPkgUnpacker = get_processor("FlatPkgUnpacker")
p = FlatPkgUnpacker({"flat_pkg_path": pkg, "destination_path": os.path.join(d, "out")})
p.process()
assert os.path.isfile(os.path.join(d, "out/App.pkg/Payload/Applications/Foo.app/run"))
print("FlatPkgUnpacker OK")
# PkgPayloadUnpacker on a raw payload file
raw = os.path.join(d, "Payload"); open(raw, "wb").write(F.pbzx(F.payload_cpio()))
PP = get_processor("PkgPayloadUnpacker")
PP({"pkg_payload_path": raw, "destination_path": os.path.join(d, "o2")}).process()
assert os.path.isfile(os.path.join(d, "o2/Applications/Foo.app/run"))
print("PkgPayloadUnpacker OK")
