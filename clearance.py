"""Recheck an exported clearance schedule against versioned, structured drawing notes."""
import csv
import io
import json
import re
from decimal import Decimal, DecimalException

FACTORS = {"mm": Decimal("1"), "m": Decimal("1000"), "cm": Decimal("10"), "in": Decimal("25.4")}


def number(x):
    text = str(x).strip()
    if len(text) > 60 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        raise ValueError("ambiguous number")
    d = Decimal(text)
    if not d.is_finite() or len(d.as_tuple().digits) > 18 or abs(d.adjusted()) > 12:
        raise ValueError("invalid number")
    return d


def as_mm(x, unit):
    return number(x) * FACTORS[unit]


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("ambiguous field")
        result[k] = v
    return result


def checks(notes, export, scope, path):
    """Select by explicit governing status and scope, never by lexical order."""
    try:
        versions = json.loads(notes, object_pairs_hook=unique, parse_float=Decimal)["revisions"]
        scoped = [v for v in versions if v["scope"] == scope]
        if any(v["status"] not in ("governing", "superseded") for v in scoped):
            raise ValueError("unresolved status")
        doc, = [v for v in scoped if v["status"] == "governing"]
        if not all(isinstance(s,str) and s.strip() for s in (scope,path,doc["sheet"],*(v["revision"] for v in scoped))) or len({v["revision"] for v in scoped}) != len(scoped):
            raise ValueError("revision conflict")
        rules = doc["rules"]
        ids = [r["item"] for r in rules]
        if not ids or len(ids) != len(set(ids)) or not all(isinstance(i,str) and i.strip() for i in ids):
            raise ValueError("invalid requirements")
        src = path + "#" + doc["sheet"]
        if not doc["sheet"]:
            raise ValueError("no sheet")
        rows = csv.DictReader(io.StringIO(export.decode("utf-8-sig")), strict=True)
        if rows.fieldnames != ["item","value","unit"]:
            raise ValueError("schema")
        data = {}
        for row in rows:
            key = row["item"]
            if key in data or None in row or key not in ids:
                raise ValueError("unexpected/duplicate row")
            data[key] = row
        result = []
        for rule in rules:
            key = rule["item"]
            deps = rule.get("depends", [])
            if not isinstance(deps,list) or key in deps or len(deps)!=len(set(deps)) or set(deps)-set(ids):
                raise ValueError("unresolved dependency")
            unit = rule["unit"]
            limit = as_mm(rule["min"], unit)
            tol = as_mm(rule.get("tolerance", 0), unit)
            if min(limit,tol)<0 or tol>limit:
                raise ValueError("invalid bound")
            raw = data.get(key)
            actual = as_mm(raw["value"], raw["unit"]) if raw else None
            margin = actual - limit + tol if raw else None
            result.append(dict(item=key,source=src,revision=doc["revision"],scope=scope,
                         input=raw,unit="mm",rule=">=",limit=str(limit),tolerance=str(tol),
                         depends=deps,method="reopen CSV and convert",measured=None if not raw else str(actual),
                         margin=None if not raw else str(margin),
                         status="unknown" if not raw else ("pass" if margin>=0 else "fail")))
        return result
    except (LookupError,ValueError,TypeError,AttributeError,DecimalException,csv.Error,RecursionError):
        return [dict(item=scope,status="unknown",source=path,reason="missing, ambiguous or invalid evidence or export")]


def accepted(rows):
    return bool(rows) and all(row["status"] == "pass" for row in rows)


async def verify(io, source, output, scope):
    try:
        notes = await io.read(source)
        export = await io.read(output)
    except (OSError,ValueError,TimeoutError):
        return None, [dict(item=scope,status="unknown",source=source,reason="cannot reopen input or output")]
    return export, checks(notes, export, scope, source)
