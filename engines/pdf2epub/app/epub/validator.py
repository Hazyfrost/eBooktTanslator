"""EPUB 结构自检 + EPUBCheck 封装。"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lxml import etree

NS = {"opf": "http://www.idpf.org/2007/opf",
      "xhtml": "http://www.w3.org/1999/xhtml",
      "cnt": "urn:oasis:names:tc:opendocument:xmlns:container"}


def validate_epub(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    problems: list[str] = []
    if not target.is_file():
        return {"ok": False, "problems": ["文件不存在"]}
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        if not names or names[0] != "mimetype":
            problems.append("mimetype 不是第一个文件")
        else:
            info = archive.getinfo("mimetype")
            if info.compress_type != zipfile.ZIP_STORED:
                problems.append("mimetype 被压缩")
            if archive.read("mimetype") != b"application/epub+zip":
                problems.append("mimetype 内容错误")
        if "META-INF/container.xml" not in names:
            problems.append("缺少 META-INF/container.xml")
        else:
            container = etree.fromstring(archive.read("META-INF/container.xml"))
            rootfile = container.find(".//cnt:rootfile", NS)
            if rootfile is None:
                problems.append("container.xml 缺少 rootfile")
                return {"ok": False, "problems": problems}
            opf_path = rootfile.get("full-path", "")
            if opf_path not in names:
                problems.append(f"缺少 OPF: {opf_path}")
                return {"ok": False, "problems": problems}
            opf = etree.fromstring(archive.read(opf_path))
            base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
            manifest: dict[str, str] = {}
            for item in opf.findall(".//opf:manifest/opf:item", NS):
                href = item.get("href", "")
                manifest[item.get("id", "")] = href
                full = base + href
                if full not in names:
                    problems.append(f"manifest 文件缺失: {full}")
            if not any(item.get("properties") == "nav"
                       for item in opf.findall(".//opf:manifest/opf:item", NS)):
                problems.append("缺少 nav 文档")
            spine = opf.find(".//opf:spine", NS)
            if spine is None or not spine.findall("opf:itemref", NS):
                problems.append("spine 为空")
            else:
                for itemref in spine.findall("opf:itemref", NS):
                    if itemref.get("idref") not in manifest:
                        problems.append(f"spine 引用不存在的 id: {itemref.get('idref')}")
            # Parse XHTML and check ids/links.
            ids: dict[str, set[str]] = {}
            for name in names:
                if not name.endswith(".xhtml"):
                    continue
                try:
                    tree = etree.fromstring(archive.read(name))
                except etree.XMLSyntaxError as exc:
                    problems.append(f"{name} XML 错误: {exc}")
                    continue
                ids[name] = {element.get("id") for element in tree.iter()
                             if element.get("id")}
            for name in names:
                if not name.endswith(".xhtml"):
                    continue
                tree = etree.fromstring(archive.read(name))
                for link in tree.findall(".//xhtml:a", NS):
                    href = link.get("href", "")
                    if not href or href.startswith(("http://", "https://", "mailto:")):
                        continue
                    file_part, _, fragment = href.partition("#")
                    target = name if not file_part else base + unquote(file_part)
                    if target not in names:
                        problems.append(f"{name} 链接目标缺失: {href}")
                    elif fragment and target.endswith(".xhtml"):
                        if fragment not in ids.get(target, set()):
                            problems.append(f"{name} 锚点缺失: {href}")
    return {"ok": not problems, "problems": problems}


def run_epubcheck(jar: str | Path, epub: str | Path, *, java: str = "java",
                  timeout: float = 300.0) -> dict[str, Any]:
    jar_path = Path(jar)
    if not jar_path.is_file():
        return {"ok": False, "ran": False, "problems": [f"EPUBCheck 不存在: {jar_path}"]}
    temp_dir = Path(epub).resolve().parent / ".epubcheck_tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run([java, f"-Djava.io.tmpdir={temp_dir}",
                              "-jar", str(jar_path), str(epub)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "ran": False, "problems": [f"无法运行 EPUBCheck: {exc}"]}
    output = (proc.stdout or "") + (proc.stderr or "")
    errors = [line for line in output.splitlines()
              if line.startswith(("ERROR", "FATAL"))]
    warnings = [line for line in output.splitlines() if line.startswith("WARNING")]
    return {"ok": proc.returncode == 0 and not errors, "ran": True,
            "returncode": proc.returncode, "errors": errors[:50],
            "warnings": warnings[:50], "output": output[-4000:]}


def validate_project_epub(epub: str | Path, jar: str | Path | None) -> dict[str, Any]:
    report = {"structure": validate_epub(epub)}
    if jar:
        report["epubcheck"] = run_epubcheck(jar, epub)
    return report
