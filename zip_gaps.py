"""Heuristic coverage of saved XLSX tables in a delivery ZIP, using only bytes.

Book and sheet numbers follow archive and workbook order. The first nonempty
row supplies the header columns. Ignore completely blank rows. Report the
locations and counts of gaps, never workbook text. Presence does not verify
meaning. Formulas are unresolved even if a cached value exists.
"""
from collections import Counter
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
P = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class Limit(Exception):
    """Supported subset or resource limit exceeded."""


def _check(ok):
    if not ok:
        raise ValueError()


def _bound(ok):
    if not ok:
        raise Limit()


def _open(data, budget):
    _check(isinstance(data, bytes) and data)
    _bound(len(data) <= 32 << 20)
    # Bound central directory growth before zipfile allocates its entry lists.
    _bound(data.count(b'PK\x01\x02') <= 2048)
    z = ZipFile(BytesIO(data))
    try:
        entries = z.infolist()
        _check(entries and len(entries) == len(set(z.namelist())))
        budget[0] -= sum(e.file_size for e in entries)
        _bound(budget[0] >= 0 and len(entries) <= 2000)
        for e in entries:
            _bound(e.compress_type in (0, 8) and not e.flag_bits & 1)
            _check(e.orig_filename == e.filename and not e.filename.startswith('/')
                   and '\\' not in e.filename and '..' not in e.filename.split('/')
                   and e.external_attr >> 28 != 10)
        return z
    except Exception:
        z.close()
        raise


class _Builder(ET.TreeBuilder):
    """Apply bounds during parsing, including namespace-expanded keys."""
    def __init__(self):
        super().__init__()
        self.depth = self.names = 0

    def start_ns(self, prefix, uri):
        _bound(len(prefix or '') <= 128 and len(uri or '') <= 512)

    def start(self, tag, attrs):
        self.depth += 1
        self.names += len(tag) + sum(map(len, attrs))
        _bound(self.depth <= 64 and len(attrs) <= 128 and self.names <= 12 << 20)
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def _xml(z, path, root):
    _bound(z.getinfo(path).file_size <= 4 << 20)
    raw = z.read(path)
    _bound(b'\0' not in raw and b'<!' not in raw and raw.count(b'<') < 150000)
    tree = ET.fromstring(raw.decode('utf-8-sig'), parser=ET.XMLParser(target=_Builder()))
    _bound(tree.tag == root)
    return tree


def _text(node):
    return node is not None and any((t.text or '').strip() for t in node.iter(M+'t'))


def _state(cell, strings):
    # Literal, unresolved expression/error or empty. Never run or echo a formula.
    _check(all(len(cell.findall(M+key)) <= 1 for key in ('v', 'f', 'is')))
    kind = cell.get('t', 'n')
    if cell.find(M+'f') is not None or kind == 'e':
        return -1
    value = (cell.findtext(M+'v') or '').strip()
    if kind == 'inlineStr':
        return int(_text(cell.find(M+'is')))
    if not value:
        return 0
    if kind == 's':
        _check(re.fullmatch('[0-9]{1,7}', value) and int(value) < len(strings))
        return int(strings[int(value)])
    if kind == 'n':
        _check(len(value) <= 100 and '_' not in value and math.isfinite(float(value)))
    elif kind == 'b':
        _check(value in ('0', '1'))
    else:
        _bound(kind in ('str', 'd'))
    return 1


def _sheet(doc, strings, label):
    body, = doc.findall(M+'sheetData')
    header = set()
    missing = Counter()
    example = []
    rows = partial = formulas_or_errors = last = 0
    for row in body.findall(M+'row'):
        cells = {}
        index = row.get('r')
        for c in row.findall(M+'c'):
            _bound('r' in c.attrib)  # Only explicit addresses are supported.
            ref = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', c.get('r',''))
            _check(ref and ref[1] not in cells)
            _check(len(ref[1]) < 3 or ref[1] <= 'XFD')
            index = index or ref[2]
            _check(index == ref[2])
            cells[ref[1]] = _state(c, strings)
        if index is None:
            continue
        _check(re.fullmatch('[1-9][0-9]{0,6}', index) and last < int(index) <= 1048576)
        last = int(index)
        live = {k for k,v in cells.items() if v}
        if not live:
            continue
        if not header:
            header = live
            _bound(len(header) <= 256)
            continue
        rows += 1
        _bound(rows * len(header) <= 1_000_000)
        gaps = {k for k in header if cells.get(k) != 1}
        if gaps:
            partial += 1
            missing.update(gaps)
            formulas_or_errors += sum(cells.get(k) == -1 for k in gaps)
            if len(example) < 3:
                example.append(last)
    if not rows:
        return dict(item=label, status='unknown', reason='No body rows', rows=0)
    if not partial:
        return None
    cols = sorted(missing, key=lambda k: (-missing[k], len(k), k))
    result = dict(item=label, status='unknown', reason='Check blank or unresolved cells',
                  rows=rows, partial=partial, missing_cells=missing.total(),
                  missing_columns=sum(n == rows for n in missing.values()),
                  missing={k:missing[k] for k in cols[:6]}, example_rows=example)
    if formulas_or_errors:
        result['formula_or_error_cells'] = formulas_or_errors
    return result


def _book(z, book):
    index = _xml(z, 'xl/workbook.xml', M+'workbook')
    rels = _xml(z, 'xl/_rels/workbook.xml.rels', P+'Relationships')
    targets = {node.attrib['Id']:node for node in rels.findall(P+'Relationship')}
    _check(len(targets) == len(rels))
    sheets = index.findall(M+'sheets/'+M+'sheet')
    _check(sheets)
    _bound(len(sheets) <= 64)
    strings = []
    if 'xl/sharedStrings.xml' in z.namelist():
        table = _xml(z, 'xl/sharedStrings.xml', M+'sst')
        strings = [_text(node) for node in table.findall(M+'si')]
    found, seen, names = [], set(), set()
    for n, sheet in enumerate(sheets,1):
        name = sheet.attrib['name'].casefold()
        _check(name and name not in names)
        names.add(name)
        node = targets[sheet.attrib[R+'id']]
        _bound(node.attrib['Type'] == R[1:-1]+'/worksheet')
        _check(node.get('TargetMode','Internal') == 'Internal')
        target = node.attrib['Target']
        target = target[1:] if target.startswith('/') else 'xl/'+target
        _bound(re.fullmatch(r'xl/worksheets/[\w.-]{1,128}\.xml',target))
        _check(target not in seen)
        seen.add(target)
        doc = _xml(z, target, M+'worksheet')
        issue = _sheet(doc, strings, f'XLSX {book} sheet {n}')
        if issue:
            found.append(issue)
    return found


def inspect(raw: bytes) -> list[dict]:
    """Inspect only XLSX payloads. Caller separately checks outer ZIP membership and CRC."""
    found = []
    try:
        with _open(raw, [32 << 20]) as z:
            books = [x for x in z.infolist() if x.filename.lower().endswith('.xlsx')]
            _bound(len(books) <= 16)
            budget = [32 << 20]
            for i, member in enumerate(books, 1):
                try:
                    _bound(member.file_size <= 8 << 20)
                    with _open(z.read(member), budget) as book:
                        found.extend(_book(book,i))
                except Limit:
                    found.append(dict(item=f'XLSX {i}',status='unknown',reason='Unsupported or oversized workbook'))
                except Exception:
                    found.append(dict(item=f'XLSX {i}',status='fail',reason='Broken workbook or ambiguous table'))
    except Limit:
        return [dict(item='archive',status='unknown',reason='Workbook audit limit')]
    except Exception:
        return [dict(item='archive',status='fail',reason='Invalid ZIP or unsafe member')]
    found.sort(key=lambda x: (x['status'] != 'fail', 'rows' in x and not x['rows'],
                              -x.get('partial',0)))
    if len(found) > 5:
        return found[:4] + [dict(item='XLSX',status='unknown',reason='Further findings',
                                omitted=len(found)-4, empty=sum(x.get('rows')==0 for x in found[4:]))]
    return found
