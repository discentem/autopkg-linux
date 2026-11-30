"""Builders for test archives (so tests need no macOS or binary fixtures)."""
import gzip, hashlib, io, lzma, stat, struct, zlib
import xml.etree.ElementTree as ET


def newc(entries):
    """entries: list of (name, mode, data_bytes, nlink=1, ino)"""
    out = io.BytesIO()
    ino = 1
    for e in entries:
        name, mode, data = e[0], e[1], e[2]
        nlink = e[3] if len(e) > 3 else 1
        i = e[4] if len(e) > 4 else ino
        ino += 1
        nb = name.encode() + b"\0"
        hdr = b"070701" + b"".join(b"%08x" % v for v in
              (i, mode, 0, 0, nlink, 0, len(data), 0, 0, 0, 0, len(nb), 0))
        out.write(hdr + nb)
        out.write(b"\0" * ((-(110 + len(nb))) % 4))
        out.write(data)
        out.write(b"\0" * ((-len(data)) % 4))
    nb = b"TRAILER!!!\0"
    out.write(b"070701" + b"".join(b"%08x" % v for v in (0,0,0,0,1,0,0,0,0,0,0,len(nb),0)) + nb)
    out.write(b"\0" * ((-(110 + len(nb))) % 4))
    return out.getvalue()


def odc(entries):
    out = io.BytesIO()
    for name, mode, data in entries + [("TRAILER!!!", 0, b"")]:
        nb = name.encode() + b"\0"
        out.write(b"070707" + b"%06o%06o%06o%06o%06o%06o%06o%011o%06o%011o" %
                  (0, 1, mode, 0, 0, 1, 0, 0, len(nb), len(data)) + nb + data)
    return out.getvalue()


def pbzx(raw, chunk=64, compress=True):
    out = io.BytesIO(); out.write(b"pbzx"); out.write(struct.pack(">Q", chunk))
    for i in range(0, max(len(raw), 1), chunk):
        piece = raw[i:i + chunk]
        if compress:
            c = lzma.compress(piece, format=lzma.FORMAT_XZ)
            out.write(struct.pack(">QQ", len(piece), len(c)) + c)
        else:
            out.write(struct.pack(">QQ", len(piece), len(piece)) + piece)
    return out.getvalue()


def xar(tree, enc="gzip", bad_checksum=False, reverse_toc=False):
    """tree: nested dict name -> bytes | dict | ('link', target)"""
    heap = io.BytesIO()
    counter = [0]

    def build(parent, d):
        for name, v in d.items():
            counter[0] += 1
            f = ET.SubElement(parent, "file", id=str(counter[0]))
            ET.SubElement(f, "name").text = name
            if isinstance(v, dict):
                ET.SubElement(f, "type").text = "directory"
                ET.SubElement(f, "mode").text = "0755"
                build(f, v)
            elif isinstance(v, tuple):
                ET.SubElement(f, "type").text = "symlink"
                ET.SubElement(f, "link").text = v[1]
            else:
                ET.SubElement(f, "type").text = "file"
                ET.SubElement(f, "mode").text = "0644"
                body = zlib.compress(v) if enc == "gzip" else v
                data = ET.SubElement(f, "data")
                ET.SubElement(data, "length").text = str(len(body))
                ET.SubElement(data, "offset").text = str(heap.tell())
                ET.SubElement(data, "size").text = str(len(v))
                ET.SubElement(data, "encoding", style="application/x-gzip" if enc == "gzip" else "application/octet-stream")
                x = hashlib.sha1(v).hexdigest()
                ET.SubElement(data, "extracted-checksum", style="sha1").text = ("0" * 40) if bad_checksum else x
                ET.SubElement(data, "archived-checksum", style="sha1").text = hashlib.sha1(body).hexdigest()
                heap.write(body)

    root = ET.Element("xar"); toc = ET.SubElement(root, "toc")
    build(toc, tree)
    if reverse_toc:   # productbuild stores the <file> elements of a product archive in reverse; ids stay as they were
        for parent in list(toc.iter()):
            files = parent.findall("file")
            for f in files:
                parent.remove(f)
            for f in reversed(files):
                parent.append(f)
    toc_xml = ET.tostring(root)
    comp = zlib.compress(toc_xml)
    hdr = struct.pack(">4sHHQQI", b"xar!", 28, 1, len(comp), len(toc_xml), 1)
    return hdr + comp + heap.getvalue()


def payload_cpio():
    return newc([
        (".", stat.S_IFDIR | 0o755, b""),
        ("./Applications", stat.S_IFDIR | 0o755, b""),
        ("./Applications/Foo.app", stat.S_IFDIR | 0o755, b""),
        ("./Applications/Foo.app/run", stat.S_IFREG | 0o4755, b"#!/bin/sh\necho hi\n"),
        ("./Applications/link", stat.S_IFLNK | 0o777, b"Foo.app/run"),
    ])
