"""Bound checks on reopened CSV or JSON bytes against explicit source clauses."""
import csv
from decimal import Decimal, DecimalException, localcontext
import io
import json
import re

# Each family has one base unit. Similar-looking units need not be equivalent.
_UNITS = {
    name: (family, Decimal(str(scale)))
    for family, factors in enumerate((
        {"mm": 1, "cm": 10, "m": 1000, "in": "25.4", "ft": "304.8"},
        {"mm2": 1, "mm²": 1, "m2": 1000000, "m²": 1000000},
        {"N": 1, "kN": 1000, "MN": 1000000},
        {"N/m": 1, "kN/m": 1000},
        {"Pa": 1, "kPa": 1000, "MPa": 1000000, "N/mm²": 1000000,
         "N/m²": 1, "kN/m²": 1000},
        {"mA": 1, "A": 1000, "kA": 1000000},
        {"mV": 1, "V": 1000, "kV": 1000000},
        {"W": 1, "kW": 1000, "MW": 1000000},
        {"VA": 1, "kVA": 1000, "MVA": 1000000},
        {"Wh": 1, "kWh": 1000, "MWh": 1000000},
        {"mΩ": 1, "Ω": 1000, "ohm": 1000, "kΩ": 1000000},
        {"%": 1, "fraction": 100},
    )) for name, scale in factors.items()
}
_NUM = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_CLAUSE = re.compile(
    rf"([^<>=≤≥±;\r\n]{{1,160}}?)\s*(<=|>=|=|≤|≥)\s*({_NUM})\s*"
    rf"([^\s±.]+)(?:\s*±\s*({_NUM})\s*([^\s.]+))?\.?"
)


def _need(cond, message):
    if not cond:
        raise ValueError(message)


def _text(s):
    _need(isinstance(s, str) and 0 < len(s.strip()) <= 512, "invalid label")
    return s


def _num(value):
    s = str(value).strip()
    _need(len(s) <= 50 and re.fullmatch(_NUM, s), "expected a finite decimal")
    d = Decimal(s)
    _need(len(d.as_tuple().digits) <= 24 and abs(d.as_tuple().exponent) <= 24,
          "number outside supported range")
    return d


def _unique(pairs):
    obj = dict(pairs)
    _need(len(pairs) == len(obj), "duplicate key")
    return obj


def _parse(kind, raw):
    _need(isinstance(raw, bytes) and len(raw) <= 10_000_000, "invalid export")
    text = raw.decode("utf-8-sig")
    if kind == "json":
        return json.loads(text, object_pairs_hook=_unique, parse_float=_num,
                          parse_int=_num, parse_constant=_num)
    _need(kind == "csv", "unsupported format")
    rows = csv.reader(io.StringIO(text, newline=""), strict=True)
    keys = next(rows, [])
    _need(keys and len(set(keys)) == len(keys) and all(k.strip() for k in keys),
          "missing or duplicate column")
    return [dict(zip(keys, row, strict=True)) for row in rows]


def _get(obj, path):
    _need(isinstance(path, list) and 0 < len(path) <= 32, "invalid field path")
    for k in path:
        _need((isinstance(obj, list) and type(k) is int and k >= 0) or
              (isinstance(obj, dict) and isinstance(k, str)), "invalid selector")
        obj = obj[k]
    return obj


def _bound(rule, evidence):
    excerpt = _text(rule["quote"])
    source = evidence[rule["source"]]
    if isinstance(source, bytes):
        source = source.decode("utf-8-sig")
    _need(isinstance(source, str) and excerpt in source.splitlines(), "quote missing")
    parsed = _CLAUSE.fullmatch(excerpt)
    _need(parsed, "ambiguous clause")
    label, symbol, value, unit, tol, tol_unit = parsed.groups()
    _need(label.strip() and not re.search(
        r"\b(?:if|unless|except|not|or|and|superseded|obsolete|draft|optional)\b",
        label, re.I), "conditional or ambiguous requirement")
    _need(rule["op"] == {"≤": "<=", "≥": ">="}.get(symbol, symbol)
          and _num(rule["limit"]) == _num(value) and rule["unit"] == unit
          and unit in _UNITS, "source and rule disagree")
    tolerance = _num(rule.get("tolerance", 0))
    _need(tolerance >= 0 and _num(tol or 0) == tolerance
          and (tol_unit is None or tol_unit == unit), "unverified tolerance")
    return _num(value), tolerance


def _check(obj, rule, evidence, names, result):
    depends = rule.get("depends", [])
    _need(isinstance(depends, list) and set(depends) <= names
          and result["item"] not in depends, "unresolved dependency")
    result["depends"] = depends
    limit, tol = _bound(rule, evidence)
    unit, op, path = rule["unit"], rule["op"], rule["path"]
    result.update(unit=unit, rule=op, limit=str(limit), tolerance=str(tol),
                  required=rule["quote"], input=path)
    raw_unit = _get(obj, rule["unit_path"]) if "unit_path" in rule else unit
    family, scale = _UNITS[raw_unit]
    _need(_UNITS[unit][0] == family, "incompatible units")
    ratio = scale / _UNITS[unit][1]
    actual = _num(_get(obj, path)) * ratio
    delta = actual - limit
    margin = tol + {">=": delta, "<=": -delta, "=": -abs(delta)}[op]
    result.update(measured=str(actual), margin=str(margin), export_unit=raw_unit,
                  status="pass" if margin >= 0 else "fail",
                  reason="" if margin >= 0 else "outside bound")
    if "parts" in rule:
        separate = dict(result, item=result["item"] + " / sum", status="unknown",
                        method="sum exported parts", required="sum of distinct parts",
                        margin=None, rule="=", limit=None, tolerance="0")
        try:
            parts = rule["parts"]
            _need(isinstance(parts, list) and 2 <= len(parts) <= 1000
                  and path not in parts and len(set(map(tuple, parts))) == len(parts),
                  "invalid sum inputs")
            total = sum(_num(_get(obj, part)) for part in parts) * ratio
            separate.update(required=f"sum = {total} {unit}", limit=str(total),
                            margin=str(-abs(total-actual)), input=parts,
                            status="pass" if actual == total else "fail",
                            reason="" if actual == total else "exported total differs")
        except _ERRORS:
            separate["reason"] = "cannot verify sum inputs"
        return separate


_ERRORS = (AttributeError, LookupError, TypeError, ValueError, DecimalException,
           csv.Error, RecursionError)


def inspect_export(kind, data, spec, evidence):
    """Return JSON-safe rows. Every row must pass, including derived sum checks."""
    empty = dict(item="export", source="", measured=None, required=None, margin=None,
                 status="unknown", method="numeric bound", reason="invalid export or rules")
    try:
        obj = _parse(kind, data)
        rules = spec["rules"]
        _need(isinstance(rules, list) and 1 <= len(rules) <= 512, "missing rules")
        names = {_text(r["item"]) for r in rules}
        _need(len(names) == len(rules), "duplicate check name")
        _need(not any(n + " / sum" in names for n in names), "reserved name")
    except _ERRORS:
        return [empty]
    results = []
    with localcontext() as ctx:
        ctx.prec = 100
        for r in rules:
            row = dict(empty, item=r["item"], reason="missing or invalid evidence, field or rule")
            results.append(row)
            try:
                row["source"] = _text(r["source"])
                if "revision" in r:
                    row["revision"] = _text(r["revision"])
                extra = _check(obj, r, evidence, names, row)
                if extra:
                    results.append(extra)
            except _ERRORS:
                row["status"] = "unknown"
    return results
