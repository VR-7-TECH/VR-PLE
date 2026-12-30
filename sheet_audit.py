"""Reopen generated workbooks to locate structural gaps. No cell values leave the audit.

These are renderer outputs with one text header per sheet, possibly after blank lines.
Presence cannot establish correctness, and formulas are never evaluated here.
"""
import json
from pathlib import Path
import re
from zipfile import ZipFile


def _label(text, fallback):
    """Only compact, plain names may be shown. Never print formulas or whole rows."""
    if isinstance(text, str) and re.fullmatch(r"[\w][\w .()/°²%+\-]{0,47}", text.strip()):
        return text.strip()
    return fallback


def _present(cell):
    v = cell.value
    return v is not None and cell.data_type != "e" and (not isinstance(v, str) or bool(v.strip()))


def _read(sheet):
    """Read the generated header and count body rows with at least one populated column."""
    height, width = sheet.max_row, sheet.max_column
    if not height or not width or width > 256 or height*width > 2_000_000:
        raise ValueError("Unexpected dimensions")
    header = {}
    occupied = set()
    count = 0
    for cells in sheet.iter_rows():
        if not header:
            for i, cell in enumerate(cells):
                if _present(cell):
                    header[i] = _label(cell.value if cell.data_type == "s" else None, f"col{i+1}")
            continue
        filled = {i for i in header if _present(cells[i])}
        if filled:
            count += 1
            occupied.update(filled)
    return count, [name for i, name in header.items() if i not in occupied]


def audit(directory):
    """Return JSON-bounded sheet gap counts and examples from freshly rendered XLSX files."""
    report = dict(sheets=0, empty=0, partial=0, missing_columns=0, unreadable=0, issues=[])
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        report["unreadable"] = 1
        return report
    paths = sorted(p for p in root.iterdir() if p.suffix.lower() == ".xlsx")
    for index, path in enumerate(paths, 1):
        try:
            from openpyxl import load_workbook
            if index > 32 or path.is_symlink() or not path.is_file():
                raise ValueError("Unsupported output")
            with ZipFile(path) as package:
                if sum(m.file_size for m in package.infolist()) > 64 << 20:
                    raise ValueError("Oversized output")
            book = load_workbook(path, read_only=True, keep_links=False, data_only=False)
            try:
                for number, sheet in enumerate(book.worksheets, 1):
                    report["sheets"] += 1
                    name = _label(path.stem, f"book{index}") + "/" + _label(sheet.title, f"sheet{number}")
                    try:
                        rows, missing = _read(sheet)
                    except Exception:
                        report["unreadable"] += 1
                        continue
                    if not rows:
                        report["empty"] += 1
                        issue = dict(sheet=name, rows=0)
                    elif missing:
                        report["partial"] += 1
                        report["missing_columns"] += len(missing)
                        issue = dict(sheet=name, rows=rows, missing=missing[:10])
                        if len(missing)>10:
                            report["truncated"] = True
                    else:
                        continue
                    report["issues"].append(issue)
                    # Leave room for growing counts and an explicit truncation marker.
                    if len(json.dumps(report)) > 840:
                        report["issues"].pop()
                        report["truncated"] = True
            finally:
                book.close()
        except Exception:
            # A failed diagnostic must not discard other deliverables or expose source text.
            report["unreadable"] += 1
    return report
