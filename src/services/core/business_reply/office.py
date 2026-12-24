"""Read visible text and cached table values without running Office code."""
import io
import re
import zipfile
from xml.etree import ElementTree  # nosec B405

PATTERNS = {"docx": r"word/document.xml", "pptx": r"ppt/slides/slide\d+\.xml",
            "xlsx": r"xl/(sharedStrings|worksheets/sheet\d+)\.xml"}


def _text(node):
    return "".join(t.text or "" for t in node.findall(".//{*}t"))


def _sheet(root, strings):
    remaining = 16000
    for row in root.findall(".//{*}row"):
        values = []
        for cell in row.findall("{*}c"):
            value = cell.findtext("{*}v") or _text(cell)
            if cell.get("t") == "s":
                value = strings[int(value)]
            if value:
                remaining -= len(value) + 1
                if remaining < 0:
                    raise ValueError
                values.append(f"{cell.get('r', '')}={value}")
        yield " ".join(values)


def extract(data, ext):
    lines, strings = [], []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = [f for f in archive.infolist() if re.fullmatch(PATTERNS[ext], f.filename)]
        if len(files) > 150 or sum(f.file_size for f in files) > 4_000_000:
            raise ValueError
        for entry in sorted(files, key=lambda f: (len(f.filename), f.filename)):
            raw = archive.read(entry).decode("utf-8-sig")
            if "<!" in raw or "\x00" in raw:
                raise ValueError
            root = ElementTree.fromstring(raw)  # nosec B314 - no DTD or entities
            if entry.filename == "xl/sharedStrings.xml":
                strings = [_text(s) for s in root.findall("{*}si")]
            elif ext == "xlsx":
                for row in _sheet(root, strings):
                    lines.append(row)
                    if len(lines) > 16000 or len(row) > 16000:
                        raise ValueError
            else:
                lines.extend(_text(p) for p in root.findall(".//{*}p"))
            if sum(map(len, lines)) > 16000:
                raise ValueError
    return "\n".join(lines).strip()
