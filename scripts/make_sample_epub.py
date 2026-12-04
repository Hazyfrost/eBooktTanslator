"""Build a small academic-style EPUB 3 with cross-file footnotes for stage-0 checks."""
from __future__ import annotations

import base64
import sys
import zipfile
from pathlib import Path

# A real PNG with printed English labels, so the image gallery / selective
# image-text translation can be demonstrated without an external asset.
_FIGURE2_B64 = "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"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MIMETYPE = "application/epub+zip"
CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">urn:uuid:et-sample-0001</dc:identifier>
    <dc:title>The Grammar of Capital: A Study in Method</dc:title>
    <dc:language>en</dc:language>
    <dc:creator>Test Author</dc:creator>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="chapter2.xhtml" media-type="application/xhtml+xml"/>
    <item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="style.css" media-type="text/css"/>
    <item id="img" href="figure.png" media-type="image/png"/>
    <item id="img2" href="figure2.png" media-type="image/png"/>
  </manifest>
  <spine>
    <itemref idref="nav"/><itemref idref="c1"/><itemref idref="c2"/><itemref idref="notes"/>
  </spine>
</package>"""

NAV = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">
<head><title>Contents</title><link rel="stylesheet" href="style.css"/></head>
<body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol>
<li><a href="chapter1.xhtml">Chapter One: Method</a></li>
<li><a href="chapter2.xhtml">Chapter Two: Value</a></li>
<li><a href="notes.xhtml">Notes</a></li>
</ol></nav></body></html>"""

C1 = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">
<head><title>Chapter One</title><link rel="stylesheet" href="style.css"/></head>
<body><section id="ch1">
<h1>Chapter One: Method</h1>
<p>The <em>value-form</em> is not a mere label; it expresses a definite social relation.<a epub:type="noteref" href="notes.xhtml#fn1">1</a> Marx insists on this distinction throughout the manuscript.</p>
<p>We must therefore distinguish the <strong>substance of value</strong> from its <em>form of appearance</em>, a point often lost in secondary literature.<a epub:type="noteref" href="notes.xhtml#fn2">2</a></p>
<figure><img src="figure.png" alt="A diagram of the value-form"/><figcaption>Figure 1. The circuit of the value-form.</figcaption></figure>
<figure><img src="figure2.png" alt="Figure 2. Circuit of the value-form"/><figcaption>Figure 2. Circuit of the value-form: use-value, exchange and capital.</figcaption></figure>
<table><tr><th>Term</th><th>Meaning</th></tr><tr><td>Use-value</td><td>Material usefulness</td></tr></table>
<p>See also the discussion of <a href="chapter2.xhtml#sec2">exchange</a> in the next chapter.</p>
<p>Marx (1817) and Ricardo [1817, p. 42] treat the value-form (a purely social relation) differently; see also Hegel [1807] (emphasis added).</p>
<p>   </p>
</section></body></html>"""

C2 = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">
<head><title>Chapter Two</title><link rel="stylesheet" href="style.css"/></head>
<body><section id="ch2">
<h1>Chapter Two: Value</h1>
<p id="sec2">Exchange presupposes the commensurability of commodities, yet this commensurability is not given in advance.</p>
<p>The same <em>value-form</em> returns here. Any consistent translation must keep the term identical across chapters.<a epub:type="noteref" href="notes.xhtml#fn1">1</a></p>
</section></body></html>"""

NOTES = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">
<head><title>Notes</title><link rel="stylesheet" href="style.css"/></head>
<body><section epub:type="endnotes">
<h1>Notes</h1>
<aside epub:type="footnote" id="fn1"><p>On the <em>value-form</em> see the <em>Grundrisse</em>, notebook I; the term is used here in its strict sense.</p></aside>
<aside epub:type="footnote" id="fn2"><p>Substance and form must not be conflated; cf. the discussion in Chapter Two.</p></aside>
</section></body></html>"""

CSS = "body { font-family: serif; } aside { font-size: 0.9em; }\n"
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000100ffff030000060005"
    "57bfabd40000000049454e44ae426082"
)


def figure2_png() -> bytes:
    if _FIGURE2_B64 and not _FIGURE2_B64.startswith("__"):
        return base64.b64decode(_FIGURE2_B64)
    fallback = Path(__file__).resolve().parent.parent / "data" / "sample" / "figure2.png"
    return fallback.read_bytes() if fallback.exists() else PNG


def build(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "META-INF/container.xml": CONTAINER.encode("utf-8"),
        "OEBPS/content.opf": OPF.encode("utf-8"),
        "OEBPS/nav.xhtml": NAV.encode("utf-8"),
        "OEBPS/chapter1.xhtml": C1.encode("utf-8"),
        "OEBPS/chapter2.xhtml": C2.encode("utf-8"),
        "OEBPS/notes.xhtml": NOTES.encode("utf-8"),
        "OEBPS/style.css": CSS.encode("utf-8"),
        "OEBPS/figure.png": PNG,
        "OEBPS/figure2.png": figure2_png(),
    }
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), MIMETYPE.encode(), compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            z.writestr(name, data)
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "sample" / "sample.epub"
    print(build(target))
