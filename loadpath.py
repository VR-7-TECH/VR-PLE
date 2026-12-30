"""Resultants of signed, uniform edge loads on a single closed plan.

No structural stiffness, reactions or accidental torsion are inferred. The
midpoint calculation is checked against a second integration over the original
panel axes. Both use the boundary inferred by footprint to establish orientation.
"""
from math import fsum, hypot, isfinite

# Feet, for matching the input reader's geometry only.
_EPS = 2e-4
_PREFIX = "Applied plan resultants"


def _require(ok):
    if not ok:
        raise ValueError("Inconsistent line load or footprint")


def _identifier(name):
    _require(isinstance(name, str) and 0 < len(name) <= 128
             and name.isprintable() and name.strip() == name)
    return name


def _fit(group, x, y, tx, ty, length):
    """Match a line by all its projected intervals and one consistent face."""
    spans, sides = [], {-1, 0, 1}
    for p in group:
        coords = []
        for a, b in ((p["x_ft"], p["y_ft"]), (p["x2_ft"], p["y2_ft"])):
            distance = (a - x)*ty - (b - y)*tx
            sides = {i for i in sides if abs(distance-i*p["thickness_in"]/24) <= _EPS}
            if not sides:
                return False
            coords.append((a - x)*tx + (b - y)*ty)
        spans.append(sorted(coords))
    spans.sort()
    return (abs(spans[0][0]) <= _EPS and abs(spans[-1][1]-length) <= _EPS
            and all(abs(a[1]-b[0]) <= _EPS for a,b in zip(spans, spans[1:])))


def _plan(panels):
    import footprint
    shape = footprint.footprint(panels)
    _require(shape)
    ring = shape["vertices"]  # counterclockwise, even around inward corners
    groups, edges = {}, {}
    for p in panels:
        groups.setdefault(_identifier(p["line"]), []).append(p)
    for (x,y),(u,v) in zip(ring,ring[1:]+ring[:1]):
        length = hypot(u-x, v-y)
        tx, ty = (u-x)/length, (v-y)/length
        keys = [k for k,g in groups.items() if _fit(g,x,y,tx,ty,length)]
        _require(len(keys) == 1 and keys[0] not in edges)
        key = keys[0]
        # Unit intensity, measured toward the interior. The moment due to
        # each offset panel is unchanged by a translation along its normal.
        dx,dy = -ty*length,tx*length
        midpoint = dx,dy,((x+u)*dy - (y+v)*dx)/2
        parts = []
        for p in groups[key]:
            a,b,c,d = (p[k] for k in ("x_ft","y_ft","x2_ft","y2_ft"))
            # IFC endpoint order need not follow boundary traversal.
            if (c-a)*tx + (d-b)*ty < 0:
                a,b,c,d = c,d,a,b
            # Along a segment, dF=(-dy, dx), dM=x dx+y dy. Factored
            # differences avoid subtracting large squares in offset plans.
            parts.append((b-d,c-a,fsum([(c-a)*(c+a), (d-b)*(d+b)])/2))
        alternate = tuple(fsum(col) for col in zip(*parts))
        edges[key] = midpoint, alternate
    _require(edges.keys() == groups.keys())
    return edges


def _case(name, loads, edges):
    _require(loads.keys() == edges.keys())
    values, checks = [], []
    for key, (mid,alt) in edges.items():
        w = loads[key] / 1000
        _require(w or loads[key] == 0)
        values.append(tuple(v*w for v in mid))
        checks.append(tuple(v*w for v in alt))
    sums = tuple(fsum(col) for col in zip(*values))
    _require(all(isfinite(x) for x in sums))
    # Compare components before cancellation between walls. Normalize each
    # by gross component magnitude, with a one-kip or one-kip-ft floor.
    residual = max(fsum(abs(a-b) for a,b in zip(col,ref)) /
                   max(1.,fsum(map(abs,col)),fsum(map(abs,ref)))
                   for col,ref in zip(zip(*values),zip(*checks)))
    _require(residual <= 1e-7)
    return dict(scenario=name, fx_kip=sums[0], fy_kip=sums[1],
                mz_kip_ft=sums[2], residual=residual)


def enrich(report):
    """Add a complete result table or withhold it. Do not alter input tables."""
    report.pop("resultants", None)
    notes = report.setdefault("notes", [])
    notes[:] = [s for s in notes if not (isinstance(s,str) and s.startswith(_PREFIX+"."))]
    rows = report.get("loads")
    if not rows:
        return report
    try:
        _require(isinstance(rows,(list,tuple)) and len(rows) <= 32768)
        edges = _plan(report["panels"])
        cases = {}
        for row in rows:
            case = cases.setdefault(_identifier(row["scenario"]), {})
            line = _identifier(row["line"])
            w = row["line_load_plf"]
            _require(line in edges and line not in case and len(cases) <= 512
                     and type(w) in (int,float) and isfinite(w) and abs(w) < 1e12)
            case[line] = w
        result = [_case(name,loads,edges) for name,loads in cases.items()]
        worst = max(r["residual"] for r in result)
    except (ValueError, LookupError, ArithmeticError, TypeError):
        notes.append(_PREFIX+". Withheld. Check the closed plan, load coverage, units and panel alignment.")
        return report
    report["resultants"] = result
    notes.append(_PREFIX+". Each signed load is uniform along its line and positive inward. "
                 "Fx and Fy use the model axes. Mz is positive counterclockwise about model (0, 0). "
                 "Panel integration and line midpoint sums agree with maximum normalized discrepancy "
                 f"{worst:.3g}. Excludes variation within a line, extra torsional couples and support reactions.")
    return report
