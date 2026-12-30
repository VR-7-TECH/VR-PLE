"""Infer a single orthogonal ring from labeled, positioned wall segments.

Measures gross plan geometry only. No assumption about roof coverage, openings,
usable deck area, pressure sign, load assignment or structural performance.
"""
import math
from collections import defaultdict

# Geometric screening tolerance in feet, not a construction tolerance.
_EPS = 1e-4


def _check(ok):
    if not ok:
        raise ValueError("Unresolved footprint")


def _num(v):
    _check(type(v) in (int, float) and math.isfinite(v) and abs(v) < 1e8)
    return float(v)


def _lines(panels):
    _check(4 <= len(panels) <= 4096)
    raw = []
    for p in panels:
        name = p["line"]
        _check(isinstance(name, str) and name.strip())
        x,y,u,v,t = [_num(p[k]) for k in ("x_ft","y_ft","x2_ft","y2_ft","thickness_in")]
        length = math.hypot(u-x,v-y)
        _check(length > 8*_EPS and t/24 > 4*_EPS)
        if "width_ft" in p:
            _check(abs(_num(p["width_ft"])-length) <= _EPS)
        raw.append((length,name,x,y,u,v,t/24))

    # The longest segment defines a stable orthogonal basis for rotated plans.
    longest,_,ox,oy,ex,ey,_ = max(raw)
    c,s = (ex-ox)/longest,(ey-oy)/longest
    def local(x,y):
        return ((x-ox)*c+(y-oy)*s, (y-oy)*c-(x-ox)*s)
    def world(x,y):
        return [ox+x*c-y*s, oy+x*s+y*c]
    groups = defaultdict(list)
    for _,name,x,y,u,v,half in raw:
        a,b = local(x,y),local(u,v)
        i = int(abs(b[1]-a[1]) > abs(b[0]-a[0]))
        _check(abs(a[1-i]-b[1-i]) <= _EPS)
        start,end = sorted((a[i],b[i]))
        groups[name].append((i,start,end,a[1-i],b[1-i],half))
    _check(4 <= len(groups) <= 256)
    lines = []
    for name in sorted(groups):
        parts = sorted(groups[name])
        axis = parts[0][0]
        _check(all(r[0]==axis for r in parts))
        _check(all(abs(a[2]-b[1]) <= _EPS for a,b in zip(parts,parts[1:])))
        # Centerlines or one consistently chosen face on the entire run.
        # At corners, the other run's endpoint determines which is supported.
        candidates = []
        for side in (-1,0,1):
            offsets = [n+side*h for _,_,_,n1,n2,h in parts for n in (n1,n2)]
            lo,hi = min(offsets), max(offsets)
            if hi-lo <= _EPS:
                candidates.append((side,lo,hi))
        _check(candidates)
        lines.append((axis,(parts[0][1],parts[-1][2]),candidates))
    return lines,world,math.fsum(r[0] for r in raw)


def _corners(lines):
    # Each endpoint must have exactly one reciprocal perpendicular mate.
    mates = {}
    modes = set()
    for i,(axis,ends,offsets) in enumerate(lines):
        sides = set()
        for k,t in enumerate(ends):
            choices = []
            for j,(other,limits,faces) in enumerate(lines):
                if axis==other or not any(hi-_EPS <= t <= lo+_EPS for _,lo,hi in faces):
                    continue
                for h,n in enumerate(limits):
                    for side,lo,hi in offsets:
                        if hi-_EPS <= n <= lo+_EPS:
                            choices.append((j,h,n,side))
            _check(len(choices)==1)
            j,h,n,side = choices[0]
            sides.add(side)
            mates[i,k] = ((j,h), (n,t) if axis else (t,n))
        _check(len(sides)==1)
        modes.add(bool(side))
    _check(len(modes)==1)
    for a,(b,v) in mates.items():
        _check(mates[b]==(a,v))

    # Both end joints must describe the same straight run. Average the
    # tiny offsets accepted above so that each strip edge is truly axial.
    normals = []
    for i,(axis,_,_) in enumerate(lines):
        a,b = [mates[i,k][1][1-axis] for k in (0,1)]
        _check(abs(a-b) <= _EPS)
        normals.append((a+b)/2)
    at = (0,0)
    visited,vertices = set(),[]
    while at[0] not in visited:
        i,k = at
        visited.add(i)
        j = mates[at][0][0]
        x,y = (i,j) if lines[i][0] else (j,i)
        vertices.append((normals[x],normals[y]))
        at = mates[i,1-k][0]
    _check(at==(0,0) and len(visited)==len(lines))
    return vertices, ("faces" if modes.pop() else "centerlines")


def _geometry(vertices,expected):
    pairs = list(zip(vertices,vertices[1:]+vertices[:1]))
    # The orthogonal segment boxes coincide with their segments.
    boxes = [tuple((min(a,b),max(a,b)) for a,b in zip(p,q)) for p,q in pairs]
    for i,box in enumerate(boxes):
        for j in range(i+2,len(boxes)):
            if i==0 and j==len(boxes)-1:
                continue
            _check(any(max(a,c) > min(b,d)+_EPS for (a,b),(c,d) in zip(box,boxes[j])))
    perimeter = math.fsum(math.dist(a,b) for a,b in pairs)
    _check(abs(perimeter-expected) <= _EPS*len(pairs))
    area = math.fsum(a*d-b*c for (a,b),(c,d) in pairs)/2
    _check(abs(area) > _EPS**2)
    # Independently integrate vertical slices. Multiple intervals per slice
    # handle reentrant corners without assuming a rectangular footprint.
    xs = sorted(set(x for x,_ in vertices))
    strips = []
    for lo,hi in zip(xs,xs[1:]):
        mid = (lo+hi)/2
        if mid == lo or mid == hi:
            continue
        ys = sorted(y for (x,y),(u,_) in pairs if min(x,u)<mid<max(x,u))
        _check(ys and not len(ys)%2)
        strips.extend((hi-lo)*(b-a) for a,b in zip(ys[::2],ys[1::2]))
    _check(math.isclose(math.fsum(strips),abs(area),rel_tol=1e-9,abs_tol=_EPS**2))
    if area<0:
        vertices.reverse()
    return abs(area),perimeter


def footprint(panels):
    """Return inferred plan metrics or None on gaps, ambiguity or unsupported input."""
    try:
        lines,world,expected = _lines(panels)
        ring,mode = _corners(lines)
        area,perimeter = _geometry(ring,expected)
        pts = [world(*p) for p in ring]
        start = pts.index(min(pts))
        pts = pts[start:]+pts[:start]
        concave = []
        for (ax,ay),(x,y),(bx,by) in zip(pts[-1:]+pts[:-1],pts,pts[1:]+pts[:1]):
            if (x-ax)*(by-y) - (y-ay)*(bx-x) < 0:
                concave.append([x,y])
        return dict(area_ft2=area,perimeter_ft=perimeter,vertices=pts,concave=concave,
                    method=f"Inferred from a closed ring of wall {mode}. Shoelace and strip areas agree.")
    except (ValueError,TypeError,LookupError,ArithmeticError):
        return None
