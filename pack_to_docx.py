#!/usr/bin/env python3
"""
pack_to_docx.py  --  Air-gap transfer encoder (Python 3 standard library only).

WHAT IT DOES
  Bundles every file in this folder into a gzip tar, encodes it as base32 text,
  and writes that text into the BODY of a Word document. Body text is what
  reliably survives Word opening + re-saving a .docx (Word rewrites the OOXML
  zip, but visible paragraph text is preserved). base32 (A-Z 2-7) is used on
  purpose: it contains none of the characters Word's AutoFormat mangles
  (no "/" -> fraction, no "--" -> em dash, no quotes -> smart quotes).

RUN THIS ON THE OPEN (internet) SIDE
  python pack_to_docx.py [SRC_DIR] [OUT_DIR]
    SRC_DIR  defaults to the folder containing this script
    OUT_DIR  defaults to SRC_DIR/docx-to-carry

  Produces three Word files in OUT_DIR -- these .docx are what you physically
  carry across the boundary:
    READ-ME-FIRST.docx   human steps + the bundle's SHA-256 fingerprint
    unpack.docx          the DECODER (its body is a runnable Python script)
    payload.docx         the encoded bundle (base32 between BEGIN/END markers)

ON THE CLOSED SIDE  (only a stdlib Python 3 is required)
  1. Open unpack.docx in Word -> File > Save As > "Plain Text (*.txt)",
     name it  unpack.py  (in the File Conversion dialog keep the default/UTF-8
     encoding and leave "Insert line breaks" UNCHECKED).
  2. Put payload.docx next to unpack.py.
  3. Run:  python unpack.py payload.docx
     It rebuilds the folder under ./unpacked/ and prints the SHA-256 so you can
     compare it to READ-ME-FIRST.docx.
"""

import base64
import gzip
import hashlib
import io
import os
import sys
import tarfile
import zipfile

BEGIN_MARK = "BEGIN PAYLOAD (do not edit between the markers)"
END_MARK = "END PAYLOAD"
LINE = 76  # base32 chars per paragraph

# --------------------------------------------------------------------------
# The decoder. This exact text becomes the body of unpack.docx, one source
# line per Word paragraph, so "Save As > Plain Text" yields a runnable .py.
# Keep it ASCII and keep every line short so Word never wraps it.
# --------------------------------------------------------------------------
DECODER_PY = r'''#!/usr/bin/env python3
# unpack.py -- rebuild the transferred folder from payload.docx
# Standard library only. Usage:  python unpack.py [payload.docx] [out_dir]
import sys, os, re, io, base64, tarfile, zipfile
from html import unescape

BEGIN = "BEGIN PAYLOAD"
END = "END PAYLOAD"
ALPHABET = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567=")

def paragraphs(docx_path):
    with zipfile.ZipFile(docx_path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    out = []
    for block in re.split(r"</w:p>", xml):
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", block, re.S)
        out.append(unescape("".join(texts)))
    return out

def payload_b32(paras):
    started = False
    buf = []
    for p in paras:
        s = p.strip()
        if not started:
            if s.startswith(BEGIN):
                started = True
            continue
        if s.startswith(END):
            break
        buf.append(p)
    text = "".join(buf)
    return "".join(c for c in text if c in ALPHABET)

def main():
    docx = sys.argv[1] if len(sys.argv) > 1 else "payload.docx"
    out = sys.argv[2] if len(sys.argv) > 2 else "unpacked"
    b32 = payload_b32(paragraphs(docx))
    if not b32:
        print("ERROR: no payload found in", docx)
        sys.exit(1)
    raw = base64.b32decode(b32)
    print("decoded bytes:", len(raw))
    print("SHA-256:", __import__("hashlib").sha256(raw).hexdigest())
    bio = io.BytesIO(raw)
    with tarfile.open(fileobj=bio, mode="r:gz") as tar:
        try:
            tar.extractall(out, filter="data")
        except TypeError:
            tar.extractall(out)
    print("Extracted to:", os.path.abspath(out))

if __name__ == "__main__":
    main()
'''


def xml_escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def para_xml(text):
    if text == "":
        return "<w:p/>"
    return ('<w:p><w:r><w:t xml:space="preserve">'
            + xml_escape(text) + "</w:t></w:r></w:p>")


def write_docx(path, paragraphs):
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>')
    body = "".join(para_xml(p) for p in paragraphs)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>' + body
        + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr>'
        '</w:body></w:document>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)


def collect_files(src, out):
    out_abs = os.path.abspath(out)
    for root, _dirs, files in os.walk(src):
        if os.path.abspath(root).startswith(out_abs):
            continue
        for name in files:
            full = os.path.join(root, name)
            if name.lower().endswith(".docx"):
                continue
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            yield full, rel


def main():
    src = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    out = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else os.path.join(src, "docx-to-carry")
    os.makedirs(out, exist_ok=True)

    # 1) tar.gz the folder (deterministic-ish), build a manifest
    raw = io.BytesIO()
    manifest = []
    files = sorted(collect_files(src, out), key=lambda t: t[1])
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            for full, rel in files:
                data = open(full, "rb").read()
                manifest.append((hashlib.sha256(data).hexdigest(), rel))
                ti = tarfile.TarInfo(name=rel)
                ti.size = len(data)
                ti.mtime = 0
                tar.addfile(ti, io.BytesIO(data))
            sums = "".join("%s  %s\n" % (h, r) for h, r in manifest).encode()
            ti = tarfile.TarInfo(name="SHA256SUMS.txt")
            ti.size = len(sums)
            ti.mtime = 0
            tar.addfile(ti, io.BytesIO(sums))
    blob = raw.getvalue()
    digest = hashlib.sha256(blob).hexdigest()

    # 2) base32 encode -> paragraphs
    b32 = base64.b32encode(blob).decode("ascii")
    chunks = [b32[i:i + LINE] for i in range(0, len(b32), LINE)]

    # 3) payload.docx
    payload_paras = [
        "Trino Vertica timestamp connector -- transfer payload.",
        "Decode with unpack.py (see READ-ME-FIRST.docx). Do NOT edit the text below.",
        "SHA-256 of bundle: " + digest,
        "",
        BEGIN_MARK,
    ] + chunks + [END_MARK]
    write_docx(os.path.join(out, "payload.docx"), payload_paras)

    # 4) unpack.docx  (body is the decoder script)
    write_docx(os.path.join(out, "unpack.docx"), DECODER_PY.split("\n"))

    # 5) READ-ME-FIRST.docx
    readme = [
        "TRINO VERTICA TIMESTAMP CONNECTOR -- READ ME FIRST",
        "",
        "This Word bundle carries a code folder across the air gap. Three files:",
        "  - READ-ME-FIRST.docx  (this file)",
        "  - unpack.docx         (the decoder; its body is a Python script)",
        "  - payload.docx        (the encoded folder)",
        "",
        "STEP 1 - get the decoder out of Word:",
        "  Open unpack.docx in Word. File > Save As > 'Plain Text (*.txt)'.",
        "  Name it  unpack.py  . In the File Conversion dialog keep the default",
        "  (or UTF-8) encoding and leave 'Insert line breaks' UNCHECKED.",
        "",
        "STEP 2 - decode the payload (needs only a standard Python 3):",
        "  Put payload.docx next to unpack.py, then run:",
        "      python unpack.py payload.docx",
        "  Files are rebuilt under ./unpacked/ .",
        "",
        "STEP 3 - verify integrity:",
        "  unpack.py prints a SHA-256. It must equal the value below.",
        "  Bundle SHA-256:",
        "      " + digest,
        "  (./unpacked/SHA256SUMS.txt also lists a hash per file.)",
        "",
        "STEP 4 - install the connector:",
        "  In ./unpacked/ read SWITCH-CONNECTOR.md (how to switch the running",
        "  connector) and BUILD-AND-DEPLOY.md (how to build the patched image).",
        "",
        "Note: only the .docx files can cross the boundary. Re-saving them in Word",
        "is safe -- the payload lives in the document body text and is recovered",
        "even after Word rewrites the file.",
    ]
    write_docx(os.path.join(out, "READ-ME-FIRST.docx"), readme)

    print("Packed %d files (%d bytes gz) -> %s" % (len(files), len(blob), out))
    print("Bundle SHA-256:", digest)
    for h, r in manifest:
        print("  %s  %s" % (h[:12], r))


if __name__ == "__main__":
    main()
