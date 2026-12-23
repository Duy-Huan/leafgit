"""A PDF small enough to write by hand, for tests of the reference store.

Real poppler reads it. Where poppler is missing (the unit test job), `fake_poppler` puts stand-ins
for `pdftotext` and `pdfinfo` on PATH that understand exactly these files.
"""

from __future__ import annotations

import sys
from pathlib import Path

Line = tuple[int, str]  # (letter size, text)


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def write_pdf(path: Path, *pages: list[Line], title: str = "", note: str = "") -> Path:
    """Write a PDF with these lines on its pages; `note` changes the bytes, not the text."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", f"<< /Title ({_escape(title)}) >>"]
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for lines in pages:
        ops, y = [], 740
        for size, text in lines:
            ops.append(f"BT /F1 {size} Tf 40 {y} Td ({_escape(text)}) Tj ET")
            y -= size + 12
        stream = "\n".join(ops)
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {len(objects)} 0 R /Resources << /Font << /F1 4 0 R >> >> >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = f"%PDF-1.4\n%{note}\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n{table}"
    out += f"trailer\n<< /Size {size} /Root 1 0 R /Info 3 0 R >>\nstartxref\n"
    out += f"{out.index('xref')}\n%%EOF\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out, encoding="latin-1")
    return path


def paper(
    path: Path, title: str, *, doi: str = "", arxiv: str = "", cites: str = "", note: str = ""
) -> Path:
    """The first pages of a paper: a big title, authors, its DOI, and a citation of another."""
    first: list[Line] = [(20, title), (10, "Jane Smith and John Doe")]
    if arxiv:
        first.append((8, f"arXiv:{arxiv}v1 [cs.LG] 3 Jan 2024"))
    first.append((9, "Abstract. We compare our method with earlier work."))
    if doi:
        first.append((8, f"Digital Object Identifier {doi}"))
    second: list[Line] = [(10, "The method reaches 91.2 percent accuracy.")]
    second.append((10, "The signal passes nine small gates in a row before it reaches the reader."))
    if cites:
        second.append((9, f"[1] An earlier work, doi: {cites}"))
    return write_pdf(path, first, second, note=note)


_FAKE = r"""
import re, sys
from pathlib import Path
args = sys.argv[1:]
data = Path(args[args.index("--") + 1]).read_text(encoding="latin-1")
if "LOCKED" in data[:80]:
    sys.exit("Command Line Error: Incorrect password")
def plain(text):
    return re.sub(r"\\(.)", r"\1", text)
if TOOL == "pdfinfo":
    print("Title:          " + plain(re.search(r"/Title \((.*?)\) >>", data).group(1)))
    sys.exit()
pages = re.findall(r"stream\n(.*?)\nendstream", data, re.S)
if "-l" in args:
    pages = pages[: int(args[args.index("-l") + 1])]
lines = [re.findall(r"/F1 (\d+) Tf 40 (\d+) Td \((.*)\) Tj", page) for page in pages]
if "-bbox-layout" not in args:
    sys.stdout.write("".join("\n".join(plain(t) for _, _, t in page) + "\n\f" for page in lines))
    sys.exit()
from xml.sax.saxutils import escape
print('<html xmlns="http://www.w3.org/1999/xhtml"><body>')
for size, y, text in lines[0]:
    words = "".join("<word>%s</word>" % escape(w) for w in plain(text).split())
    box = (y, int(y) + int(size), words)
    print('<line xMin="40" yMin="%s" xMax="500" yMax="%d">%s</line>' % box)
print("</body></html>")
"""


def fake_poppler(folder: Path) -> Path:
    """Write the stand-ins into `folder`, which the caller puts first on PATH."""
    folder.mkdir(parents=True, exist_ok=True)
    for tool in ("pdftotext", "pdfinfo"):
        script = folder / tool
        script.write_text(f"#!{sys.executable}\nTOOL = {tool!r}\n{_FAKE}", encoding="utf-8")
        script.chmod(0o755)
    return folder
