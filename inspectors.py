"""Read-only, task-local checks on export bytes. No file or network access.

A pass applies only to the named property. Supply the independent contract
and source evidence separately from the export. See inspectors.md.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext
from io import BytesIO
import json
import math
import re
import struct
from xml.etree import ElementTree as ET
import zipfile
import zlib


GUIDE = """Use only source-backed rules, never inferred approvals. Specs by kind:
drawing: {source, frames:{id:{origin_mm:[x,y],unit,scale,rotation_deg}},
boxes:{id:{frame,size,...}}, clearances:[{a,b,min_mm,tolerance_mm?}]}.
Reads 2D JSON with frames and boxes {frame,center:[x,y],size:[w,h],rotation_deg}.
xlsx: {source,sheet,cells:{ref:value},formulas:{ref:"=..."},totals:{ref:{parts:[refs],tolerance?}},
preserve:[refs]}. Omit unused fields. Use original template bytes for preserve.
memo: {required_roles:[roles],claims:[{role,source,text,quote,earliest?,latest?}]}.
Requires exact lines 'text [source]' or 'text YYYY-MM-DD [source]' with date bounds,
and exact quote in separately read evidence for that source. Check meaning independently."""


class _Issue(ValueError):
    """A safe, short message to return to the solver."""


def _need(test, problem):
    if not test:
        raise _Issue(problem)


def _text(value):
    _need(isinstance(value, str) and 0 < len(value) <= 8192 and value.strip(),
          "missing or excessive text")
    return value


def _number(x):
    _need(type(x) in (int, float, Decimal, str), "number required")
    _need(len(str(x)) <= 80 and re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", str(x)
    ), "invalid number")
    n = Decimal(str(x))
    _need(n.is_finite() and len(n.as_tuple().digits) <= 40 and
          -100 <= n.as_tuple().exponent <= 100, "unsupported numeric range")
    return n


def _nonnegative(x):
    n = _number(x)
    _need(n >= 0, "negative tolerance or limit")
    return n


def _row(item, source, measured, required, ok, reason="", margin=None):
    return dict(item=item, source=source, measured=measured, required=required,
                status="unknown" if ok is None else ("pass" if ok else "fail"),
                margin=margin, reason=reason)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _need(key not in result, "duplicate key")
        result[key] = value
    return result


_MM = {"mm": 1, "cm": 10, "m": 1000, "in": 25.4, "ft": 304.8}


def _pair(xy):
    _need(isinstance(xy, (list, tuple)) and len(xy) == 2, "2D coordinates required")
    return tuple(float(_number(v)) for v in xy)


def _rotate(point, degrees):
    x, y = point
    angle = float(_number(degrees)) % 360
    if angle % 90 == 0:
        return [(x, y), (-y, x), (-x, -y), (y, -x)][int(angle // 90)]
    s, c = math.sin(math.radians(angle)), math.cos(math.radians(angle))
    return x*c - y*s, x*s + y*c


def _frame(frame):
    unit = _text(frame["unit"])
    _need(unit in _MM, "unsupported length unit")
    scale = float(_number(frame["scale"]))
    _need(scale > 0, "scale must be positive")
    return unit, scale, _pair(frame["origin_mm"]), float(_number(frame["rotation_deg"])) % 360


def _polygon(box, frames):
    unit, scale, (ox, oy), angle = _frame(frames[box["frame"]])
    k = scale * _MM[unit]
    x, y = _rotate(_pair(box["center"]), angle)
    w, h = _pair(box["size"])
    _need(w > 0 and h > 0, "box must have positive width and height")
    rotation = angle + float(_number(box["rotation_deg"]))
    points = []
    for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        dx, dy = _rotate((i*w/2, j*h/2), rotation)
        points.append((ox + k*(x + dx), oy + k*(y + dy)))
    _need(all(abs(c) <= 1e10 for p in points for c in p), "coordinates exceed precision limits")
    _need(min(math.dist(p, q) for p, q in _edges(points)) >= 1e-5,
          "unresolvable geometry")
    return points


def _edges(polygon):
    return zip(polygon, polygon[1:] + polygon[:1])


def _point_edge(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    t = ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / (dx*dx + dy*dy)
    t = max(0., min(1., t))
    return math.dist(p, (a[0] + t*dx, a[1] + t*dy))


def _gap(a, b):
    """Signed clearance. Intersecting rectangles use minimum translation depth."""
    sep = -math.inf
    for p, q in (*_edges(a), *_edges(b)):
        dx, dy = p[0]-q[0], p[1]-q[1]
        length = math.hypot(dx, dy)
        pa, pb = ([(x*dy-y*dx)/length for x, y in poly] for poly in (a, b))
        sep = max(sep, min(pa)-max(pb), min(pb)-max(pa))
    if sep <= 0:
        return sep
    return min(_point_edge(p, u, v) for src, dst in ((a, b), (b, a))
               for p in src for u, v in _edges(dst))


def _drawing(data, spec, evidence):
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique,
                     parse_constant=lambda _: _need(False, "nonfinite JSON"))
    source, frames = _text(spec["source"]), doc["frames"]
    verified_frames = set()
    for key, expected in spec["frames"].items():
        got = frames.get(key)
        ok = got is not None and _frame(got) == _frame(expected)
        if ok:
            verified_frames.add(key)
        yield _row("frame " + key, source, got, expected, ok)
    for key, expected in spec.get("boxes", {}).items():
        got = doc["boxes"].get(key)
        _need(expected and expected.keys() <= {"frame", "center", "size", "rotation_deg"},
              "unsupported box constraint")
        yield _row("box " + key, source, got, expected, got is not None and
                   all(got.get(k) == v for k, v in expected.items()))
    _need(spec["clearances"], "no clearances supplied")
    for rule in spec["clearances"]:
        a, b = _text(rule["a"]), _text(rule["b"])
        _need(a != b, "duplicate box")
        src = _text(rule.get("source", source))
        minimum = float(_nonnegative(rule["min_mm"]))
        tol = float(_nonnegative(rule.get("tolerance_mm", 0)))
        _need(tol <= minimum, "clearance tolerance exceeds minimum")
        item = a + " to " + b + " (mm)"
        limit = {"min_mm": minimum, "tolerance_mm": tol}
        if src != source or "quote" in rule:
            original = (evidence or {}).get(src)
            if isinstance(original, bytes):
                original = original.decode("utf-8-sig")
            if not isinstance(original, str) or _text(rule.get("quote")) not in original:
                yield _row(item, src, None, limit, None, "missing rule source excerpt")
                continue
        if any(key not in doc["boxes"] for key in (a, b)):
            yield _row(item, src, None, limit, False, "missing box")
            continue
        boxes = [doc["boxes"][key] for key in (a, b)]
        if any(box["frame"] not in verified_frames for box in boxes):
            yield _row(item, src, None, limit, None, "unverified frame")
            continue
        polys = [_polygon(box, frames) for box in boxes]
        distance = _gap(*polys)
        margin = distance - minimum + tol
        eps = 64 * math.ulp(max(1., *(abs(v) for poly in polys for p in poly for v in p)))
        uncertain = 0 < abs(margin) < eps
        yield _row(item, src, distance, limit, None if uncertain else margin >= 0,
                   "near numerical boundary" if uncertain else "", margin)


# Bounded, read-only subset of SpreadsheetML. Never evaluate formulas or fetch targets.
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MAX = 8 << 20


def _xml(zf, name, root):
    _need(zf.getinfo(name).file_size <= _MAX, "XML part too large")
    raw = zf.read(name)
    _need(b"\x00" not in raw and b"<!DOCTYPE" not in raw and b"<!ENTITY" not in raw,
          "unsafe or unsupported XML")
    node = ET.fromstring(raw.decode("utf-8-sig"))
    _need(node.tag == root, "unexpected XML root")
    return node


def _rich(node):
    _need(node is not None, "missing string")
    return "".join(n.text or "" for n in node.iter(_MAIN + "t"))


def _book(data, sheet):
    _need(isinstance(data, bytes) and len(data) <= _MAX, "missing or oversized workbook")
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        _need(len(names) <= 2000 and len(names) == len(set(names)), "ambiguous archive")
        _need(sum(i.file_size for i in zf.infolist()) <= 32 << 20,
              "too much expanded data")
        _need(all(i.compress_type in (0, 8) and not (i.flag_bits & 1)
                  for i in zf.infolist()), "unsupported ZIP")
        wb = _xml(zf, "xl/workbook.xml", _MAIN + "workbook")
        sheets = _unique((n.attrib["name"], n.attrib[_REL+"id"])
                         for n in wb.findall(f"{_MAIN}sheets/{_MAIN}sheet"))
        rels = _xml(zf, "xl/_rels/workbook.xml.rels", _PKG + "Relationships")
        rel = _unique((n.attrib["Id"], n) for n in rels.findall(_PKG+"Relationship"))[sheets[sheet]]
        _need(rel.get("TargetMode", "Internal") == "Internal" and
              rel.attrib["Type"] == _REL[1:-1] + "/worksheet", "untrusted worksheet target")
        path = rel.attrib["Target"]
        path = path[1:] if path.startswith("/") else "xl/" + path
        _need(re.fullmatch(r"xl/worksheets/[\w.-]+\.xml", path), "unsupported worksheet path")
        strings = []
        if "xl/sharedStrings.xml" in names:
            table = _xml(zf, "xl/sharedStrings.xml", _MAIN + "sst")
            strings = [_rich(n) for n in table.findall(_MAIN+"si")]
        doc = _xml(zf, path, _MAIN + "worksheet")
        cells = {}
        rows = doc.findall(f"{_MAIN}sheetData/{_MAIN}row")
        for row in rows:
            for c in row.findall(_MAIN+"c"):
                ref = c.attrib["r"]
                _need(ref not in cells and re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}", ref),
                      "ambiguous cell address")
                _need("r" not in row.attrib or ref.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ") == row.attrib["r"],
                      "wrong row index")
                _need(len(c.findall(_MAIN+"v")) <= 1 and len(c.findall(_MAIN+"f")) <= 1,
                      "ambiguous cell contents")
                value = c.findtext(_MAIN+"v") or None
                formula = c.find(_MAIN+"f")
                if formula is not None:
                    _need(formula.get("t", "normal") == "normal" and formula.text,
                          "unsupported formula class")
                kind = c.get("t", "n")
                if kind == "s":
                    idx = int(value)
                    _need(0 <= idx < len(strings), "invalid shared string")
                    value = strings[idx]
                elif kind == "inlineStr":
                    value = _rich(c.find(_MAIN+"is"))
                elif kind == "n" and value is not None:
                    value = _number(value)
                elif kind not in ("n", "str", "d"):
                    value = None  # Error/boolean cells cannot satisfy a numeric or text check.
                cells[ref] = (value, formula.text if formula is not None else None,
                              c.get("s", "0"), kind)
        return list(sheets), cells


def _xlsx(data, spec, template):
    source, sheet = _text(spec["source"]), _text(spec["sheet"])
    names, cells = _book(data, sheet)
    if spec.get("preserve") or template is not None:
        _need(spec.get("preserve"), "specify which template cells to protect")
        original, before = _book(template, sheet)
        yield _row("sheet order", source, names, original, names == original)
        for ref in spec["preserve"]:
            expected, got = before[ref], cells.get(ref)
            _need(expected[3] in {"n", "s", "inlineStr", "str", "d"}, "unknown template cell")
            yield _row("template " + ref, source, str(got), str(expected), got == expected)
    for ref, expected in spec.get("cells", {}).items():
        value = cells.get(ref, (None,))[0]
        if isinstance(expected, str):
            ok = value == expected
        else:
            ok = value == _number(expected)
        yield _row("cell " + ref, source, str(value) if value is not None else None, expected,
                   None if value is None and ref in cells else ok)
    for ref, expected in spec.get("formulas", {}).items():
        formula = cells.get(ref, (None, None))[1]
        target = _text(expected).removeprefix("=")
        yield _row("formula " + ref, source, formula, target, target == formula)
        if formula and ref not in spec.get("totals", {}) and ref not in spec.get("cells", {}):
            yield _row("result " + ref, source, None, None, None, "no independent result check")
    for ref, rule in spec.get("totals", {}).items():
        parts = rule["parts"]
        _need(isinstance(parts, list) and parts and len(set(parts)) == len(parts)
              and ref not in parts, "invalid sum dependency")
        tol = _nonnegative(rule.get("tolerance", 0))
        operands = [cells.get(p, (None,))[0] for p in parts]
        for p in parts:
            if cells.get(p, (None, None))[1] and p not in spec.get("cells", {}):
                yield _row("operand " + p, source, None, None, None, "input formula needs independent value")
        value = cells.get(ref, (None,))[0]
        if not all(isinstance(x, Decimal) for x in [value, *operands]):
            yield _row("total " + ref, source, None, parts, None, "missing numeric value or cache")
            continue
        with localcontext() as ctx:
            ctx.prec = 260
            expected = sum(operands)
            margin = tol - abs(value - expected)
            yield _row("total " + ref, source, str(value), str(expected),
                       margin >= 0, "independent sum of " + ", ".join(parts), str(margin))


def _memo(data, spec, evidence):
    lines = [s.strip() for s in data.decode("utf-8-sig").splitlines()]
    roles = set()
    _need(spec["claims"], "no claims supplied")
    for rule in spec["claims"]:
        source = _text(rule["source"])
        role, quote = _text(rule["role"]), _text(rule["quote"])
        text = _text(rule["text"])
        roles.add(role)
        original = (evidence or {}).get(source)
        if isinstance(original, bytes):
            original = original.decode("utf-8-sig")
        item = role + " / " + text
        if not isinstance(original, str) or quote not in original:
            yield _row(item, source, None, quote, None, "source or exact excerpt missing")
            continue
        if "earliest" in rule or "latest" in rule:
            start, end = date.fromisoformat(rule["earliest"]), date.fromisoformat(rule["latest"])
            _need(start <= end, "contradictory date window")
            pattern = re.compile(re.escape(text) + r" (\d{4}-\d\d-\d\d) " +
                                 re.escape("[" + source + "]"))
            hits = [m[1] for line in lines if (m := pattern.fullmatch(line))]
            try:
                ok = len(hits) == 1 and start <= date.fromisoformat(hits[0]) <= end
            except ValueError:
                ok = False
            yield _row(item, source, hits, [start.isoformat(), end.isoformat()], ok,
                       "requires one cited date in the inclusive window")
        else:
            expected = f"{text} [{source}]"
            count = lines.count(expected)
            yield _row(item, source, count, 1, count == 1, "exact cited line count")
    for role in spec.get("required_roles", []):
        if role not in roles:
            yield _row(role, None, None, role, None, "no evidence rule for required role")


def inspect_export(kind, data, spec, *, template=None, evidence=None):
    """Return nonempty rows, including unknown on parse errors and unsupported input."""
    rows = []
    try:
        _need(isinstance(data, bytes) and len(data) <= _MAX, "missing or oversized export")
        fields = {"drawing": {"source", "frames", "boxes", "clearances"},
                  "xlsx": {"source", "sheet", "preserve", "cells", "formulas", "totals"},
                  "memo": {"source", "claims", "required_roles"}}
        _need(isinstance(spec, dict) and spec.keys() <= fields[kind], "unsupported field")
        if kind == "drawing":
            rows.extend(_drawing(data, spec, evidence))
        elif kind == "xlsx":
            rows.extend(_xlsx(data, spec, template))
        elif kind == "memo":
            rows.extend(_memo(data, spec, evidence))
        else:
            raise ValueError("unsupported export type")
        _need(rows, "no checks specified")
        json.dumps(rows, allow_nan=False)
    except _Issue as exc:
        return [_row("read " + str(kind), None, None, None, None, str(exc))]
    except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError,
            ET.ParseError, zipfile.BadZipFile, RuntimeError, OSError, EOFError, struct.error,
            zlib.error) as exc:
        return [_row("read " + str(kind), None, None, None, None,
                     f"{type(exc).__name__} while reading export or contract")]
    return rows
