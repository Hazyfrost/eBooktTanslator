"""Build small but structurally rich sample files for multi-format verification.

Every sample deliberately contains things that must NOT be translated or lost:
inline tags, scripts, entities, footnote references, code fences, inline code,
link targets, table pipes, indentation, CRLF, a UTF-8 BOM and Word styles.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

HTML = """<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8">
<title>The Grammar of Capital</title>
<style> p { color: red; } </style>
<script>var x = 1 < 2;</script>
</head><body>
<h1 id="ch1">Chapter One: Method</h1>
<p>The <em>value-form</em> is a social relation, not a thing. See <a epub:type="noteref" href="#fn1">[1]</a>.</p>
<p>Compare &amp; contrast: [emphasis added] and (a parenthetical note).</p>
<aside id="fn1" epub:type="footnote">Marx discusses the value-form in Capital.</aside>
<img src="fig.png" alt="Figure 2: value form">
<p>  </p>
</body></html>
"""

MARKDOWN = """# Chapter One: Method

The **value-form** is a `social relation`, not a thing. See [Capital](https://example.com/cap) for details.

> Use-value and exchange must be distinguished.

- Commodity and capital
- Method and value-form

| English | Chinese |
| --- | --- |
| value | 价值 |
| capital | 资本 |

```python
print("do not translate this code")
```

![Figure 2: value form](fig.png)

A [link with **bold** label](https://example.org) and `inline_code` end with snake_case_word.
"""

# CRLF line endings, a UTF-8 BOM, an indented line and blank-line paragraphs.
TEXT = ("Chapter One: Method\r\n\r\n"
        "The value-form is a social relation, not a thing.\r\n"
        "Compare & contrast: [emphasis added].\r\n\r\n"
        "  Indented line with (a parenthetical note).\r\n\r\n")

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>
</Types>"""
ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="%s/officeDocument" Target="word/document.xml"/></Relationships>""" % R
DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="%s/footnotes" Target="footnotes.xml"/></Relationships>""" % R
DOCUMENT_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="%s" xmlns:r="%s"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Chapter One: Method</w:t></w:r></w:p>
<w:p><w:r><w:t>The </w:t></w:r><w:r><w:rPr><w:i/></w:rPr><w:t>value-form</w:t></w:r><w:r><w:t xml:space="preserve"> is a social relation. See </w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>
<w:p><w:r><w:t>Compare &amp; contrast: [emphasis added].</w:t></w:r></w:p>
<w:p><w:r><w:t xml:space="preserve">  Indented (a parenthetical note).</w:t></w:r></w:p>
</w:body></w:document>""" % (W, R)
FOOTNOTES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:footnotes xmlns:w="%s">
<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>
<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>
<w:footnote w:id="2"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr><w:r><w:t>Marx discusses the value-form in Capital.</w:t></w:r></w:p></w:footnote>
</w:footnotes>""" % W


def build_all(folder: Path) -> dict[str, Path]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    p = folder / "sample.html"
    p.write_bytes(HTML.encode("utf-8"))
    out["html"] = p

    p = folder / "sample.md"
    p.write_bytes(MARKDOWN.encode("utf-8"))
    out["md"] = p

    p = folder / "sample.txt"
    p.write_bytes(b"\xef\xbb\xbf" + TEXT.encode("utf-8"))
    out["txt"] = p

    p = folder / "sample.docx"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in (("[Content_Types].xml", CONTENT_TYPES),
                              ("_rels/.rels", ROOT_RELS),
                              ("word/_rels/document.xml.rels", DOC_RELS),
                              ("word/document.xml", DOCUMENT_XML),
                              ("word/footnotes.xml", FOOTNOTES_XML)):
            z.writestr(name, content.encode("utf-8"))
        z.writestr("word/media/figure2.png", b"\x89PNG\r\n\x1a\nFAKE")
    out["docx"] = p
    return out
