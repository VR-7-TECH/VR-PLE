"""Integrate signed façade pressures into applied line loads for research.

All dimensions, pressure coefficients, cases and factors must come from the
caller. Results use feet and pounds, positive inward on each façade. They do
not assign lateral resistance, capacity, load paths or engineering approval.
"""
from collections import defaultdict
from decimal import Decimal
import math


def _check(test, reason):
    if not test:
        raise ValueError(reason)


def _number(x):
    _check(type(x) in (int, float, Decimal), "Expected a number")
    value = float(x)
    _check(math.isfinite(value) and (value or x == 0), "Invalid or out-of-range number")
    return value


def _name(s):
    _check(isinstance(s, str) and s and s.strip() == s and s.isprintable(), "Invalid identifier")
    return s


def _closure(a, b, total):
    """Dimensionless equilibrium error, including cancellation at zero net force."""
    scale = math.fsum((abs(a), abs(b), abs(total)))
    return abs(math.fsum((a, b, -total))) / scale if scale else 0.


def solve(panels, grid, bands, parapet, scenarios, par):
    """Return applied plf by scenario and line, deck pressure, Ke and max relative residual.

    Wall bands map names to lower/upper elevations. The separate parapet zone
    extends from deck to the individual panel top. A coefficient is required
    for every tag-zone pair in every directional column. No interpolation.
    """
    try:
        return _solve(panels, grid, bands, parapet, scenarios, par)
    except (KeyError, TypeError, ArithmeticError, IndexError) as exc:
        raise ValueError("Missing or invalid pressure input") from exc


def _solve(panels, grid, bands, parapet, scenarios, par):
    _check(all(isinstance(x, dict) and x for x in (grid, bands, par)), "Missing tables")
    _check(all(isinstance(x, (list, tuple)) and x for x in (panels, scenarios)), "Missing rows")
    keys = ("h", "zg", "v", "kd", "kzt", "ke_exp", "scale", "kz_scale", "zg_ref",
            "exponent", "zmin", "asd")
    data = {k: _number(par[k]) for k in keys}
    _check(all(data[k] > 0 for k in keys if k not in ("zg", "ke_exp", "zmin"))
           and data["zmin"] >= 0, "Invalid pressure parameters")
    h = data["h"]
    ke = _number(math.exp(data["ke_exp"] * data["zg"]))

    def pressure(z):
        kz = data["kz_scale"] * (max(z, data["zmin"]) / data["zg_ref"]) ** data["exponent"]
        q = _number(data["scale"] * kz * data["kzt"] * data["kd"] * ke * data["v"]**2)
        _check(q > 0, "Pressure outside supported range")
        return q

    qh = pressure(h)
    _check(_name(parapet) not in bands, "Parapet must be separate from wall bands")
    strips = []
    for zone, span in bands.items():
        _check(isinstance(span, (list, tuple)) and len(span) == 2, "Invalid zone limits")
        strips.append((_number(span[0]), _number(span[1]), _name(zone)))
    strips.sort()
    cursor = 0.
    for lo, hi, _ in strips:
        _check(lo == cursor and hi > lo, "Wall bands must be contiguous and increasing")
        cursor = hi
    _check(cursor == h, "Wall bands must extend from base to deck")

    widths = defaultdict(list)
    patches, tags = {}, set()
    for panel in panels:
        _check(isinstance(panel, dict), "Invalid panel")
        tag, line = _name(panel["tag"]), _name(panel["line"])
        width, top = _number(panel["width_ft"]), _number(panel["top_z_ft"])
        _check(tag not in tags and width > 0 and top >= h, "Duplicate mark or invalid geometry")
        tags.add(tag)
        widths[line].append(width)
        for lo, hi, zone in strips + [(h, top, parapet)]:
            key = tag + "-" + zone
            _check(key not in patches, "Ambiguous panel and zone labels")
            q = pressure(top) if zone == parapet else qh
            patches[key] = line, width * q, lo, hi
    lengths = {k: math.fsum(v) for k, v in widths.items()}
    for angle, values in grid.items():
        _check(0 <= _number(angle) < 360 and isinstance(values, dict)
               and values.keys() == patches.keys(), "Incomplete or extraneous coefficient coverage")
        for cp in values.values():
            _number(cp)

    cache, cases, rows = {}, set(), []
    residual = 0.
    for case in scenarios:
        _check(isinstance(case, dict), "Invalid scenario")
        name = _name(case["id"])
        angle, factor = case["angle"], _number(case["factor"])
        _check(name not in cases and type(angle) is int and angle in grid and factor > 0,
               "Duplicate scenario, unknown direction or invalid factor")
        cases.add(name)
        if angle not in cache:
            forces = defaultdict(list)
            for key, (line, q_width, lo, hi) in patches.items():
                rate = q_width * _number(grid[angle][key])
                force = rate * (hi - lo)
                roof = force * ((lo + hi) / 2) / h
                # Integrate complementary influence about the deck independently.
                # The base contribution reverses for pressure above the deck.
                base = rate * ((h - lo)**2 - (h - hi)**2) / (2*h)
                moment = rate * (hi**2 - lo**2) / 2
                residual = max(residual, _closure(roof, base, force),
                               _closure(roof * h, 0., moment))
                forces[line].append(roof)
            cache[angle] = {k: math.fsum(v) / lengths[k] for k, v in forces.items()}
        for line, load in sorted(cache[angle].items()):
            rows.append(dict(scenario=name, line=line,
                             line_load_plf=_number(load * factor * data["asd"])))
    _check(residual <= 1e-9, "Vertical force or moment balance failed")
    return dict(rows=rows, qh=qh, ke=ke, residual=residual)
