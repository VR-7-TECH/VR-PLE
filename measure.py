"""Read-only project data checks. No network, solver, design criteria or reference answers.

Only simple millimetre IFC wall profiles and a strict directional coefficient
CSV schema are interpreted. All engineering conclusions require separate review.
"""
import csv
import io
import math
import os
from pathlib import Path
import re
from decimal import Decimal, InvalidOperation
from collections import defaultdict

class InvalidTable(ValueError):
    pass


def require(test, reason):
    if not test:
        raise InvalidTable(reason)


def number(text):
    require(isinstance(text, str) and len(text) <= 80 and re.fullmatch(
        r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', text),
        'Missing, non-finite or malformed number')
    try:
        return Decimal(text)
    except InvalidOperation:
        raise InvalidTable('Invalid decimal') from None


def fields(text):
    """Split one parenthesized parameter list, respecting STEP quoted labels."""
    text = text.strip()
    require(text.startswith('(') and text.endswith(')'), 'Expected parameter list')
    start, depth, quoted, items = 1, 0, False, []
    for i, c in enumerate(text[1:-1], 1):
        if c == "'":
            quoted = not quoted
        elif not quoted:
            if c == '(':
                depth += 1
            elif c == ')':
                depth -= 1
                require(depth >= 0, 'Unbalanced parameter list')
            elif c == ',' and not depth:
                items.append(text[start:i].strip())
                start = i + 1
    require(not depth and not quoted, 'Incomplete STEP fields')
    return items + [text[start:-1].strip()]


def label(text):
    require(re.fullmatch(r"'(?:[^']|'')*'", text), 'Expected a plain quoted label')
    return text[1:-1].replace("''", "'")


def real(text):
    x = float(number(text))
    require(math.isfinite(x) and abs(x) < 1e12, 'Unsupported dimension')
    return x


def parse(data):
    # Semicolons inside labels must not end an entity. Comments are ignored.
    tokens = re.compile(r"'(?:[^']|'')*'|/\*.*?\*/|;", re.S)
    begin, chunks, objects = 0, [], {}
    for match in tokens.finditer(data):
        if match[0].startswith("'"):
            continue
        chunks.append(data[begin:match.start()])
        begin = match.end()
        if match[0] != ';':
            continue
        block = ''.join(chunks).strip()
        chunks.clear()
        if not block.startswith('#'):
            continue
        found = re.fullmatch(r'(#\d+)\s*=\s*(IFC\w+)\s*(\(.*\))', block, re.S)
        require(found and found[1] not in objects, 'Unsupported or duplicate STEP entity')
        require(len(objects) < 75000, 'Entity count limit reached')
        objects[found[1]] = found[2], fields(found[3])
    require(not ''.join(chunks).strip() and not data[begin:].strip(), 'Incomplete STEP file')
    unit_ids = set()
    for key, (kind, args) in objects.items():
        if kind in {'IFCSIUNIT', 'IFCCONVERSIONBASEDUNIT', 'IFCCONVERSIONBASEDUNITWITHOFFSET',
                    'IFCCONTEXTDEPENDENTUNIT'} and args[1] == '.LENGTHUNIT.':
            require(kind == 'IFCSIUNIT' and args[2:] == ['.MILLI.', '.METRE.'],
                    'Only millimetre length units are supported')
            unit_ids.add(key)
    require(unit_ids, 'Missing millimetre unit')
    for kind, args in objects.values():
        if kind == 'IFCUNITASSIGNMENT':
            require(len(unit_ids.intersection(fields(args[0]))) == 1, 'Unclear unit assignment')
    return objects


def obj(db, key, expected):
    require(key in db and db[key][0] == expected, 'Missing or unsupported IFC reference')
    return db[key][1]


def properties(db):
    optional = {'Line', 'WallLine', 'GridLine', 'PanelLine'}
    needed = {'PanelMark', 'ThicknessMm', 'StartStationMm', 'EndStationMm',
              'TopElevationMm', 'BaseElevationMm'}
    panels = {key: {} for key, (kind, _) in db.items() if kind == 'IFCWALL'}
    require(panels, 'No IFCWALL panels')
    for kind, args in db.values():
        if kind != 'IFCRELDEFINESBYPROPERTIES':
            continue
        targets = set(fields(args[4])) & panels.keys()
        if not targets or db[args[5]][0] != 'IFCPROPERTYSET':
            continue
        for ref in fields(db[args[5]][1][4]):
            kind, prop = db[ref]
            if kind != 'IFCPROPERTYSINGLEVALUE' or label(prop[0]) not in needed | optional:
                continue
            name = label(prop[0])
            typed = re.fullmatch(r'(IFCLABEL|IFCREAL)\s*\((.*)\)', prop[2])
            require(typed and prop[3] == '$', 'Unsupported property type or unit override')
            is_name = name == 'PanelMark' or name in optional
            require((typed[1] == 'IFCLABEL') == is_name, 'Incorrect property type')
            value = label(typed[2].strip()) if is_name else real(typed[2].strip())
            for target in targets:
                require(name not in panels[target], 'Ambiguous property')
                panels[target][name] = value
    panels = {k:v for k,v in panels.items() if 'PanelMark' in v}
    require(panels and all(needed <= p.keys() for p in panels.values()), 'Incomplete panel properties')
    return panels


def check_shape(db, shape, p, tol):
    reps = fields(obj(db, shape, 'IFCPRODUCTDEFINITIONSHAPE')[2])
    bodies = [obj(db, ref, 'IFCSHAPEREPRESENTATION') for ref in reps]
    bodies = [r for r in bodies if r[1] == "'Body'" and r[2] == "'SweptSolid'"]
    require(len(bodies) == 1 and len(fields(bodies[0][3])) == 1, 'Expected one swept body')
    solid = obj(db, fields(bodies[0][3])[0], 'IFCEXTRUDEDAREASOLID')
    profile = obj(db, solid[0], 'IFCARBITRARYCLOSEDPROFILEDEF')
    require(profile[0] == '.AREA.', 'Unsupported profile')
    pts = [tuple(map(real, fields(obj(db, ref, 'IFCCARTESIANPOINT')[0])))
           for ref in fields(obj(db, profile[2], 'IFCPOLYLINE')[0])]
    require(len(pts) == 5 and pts[0] == pts[-1] and len(set(pts)) == 4
            and all(len(x) == 2 for x in pts), 'Expected four distinct 2D corners and closure')
    length = abs(p['EndStationMm'] - p['StartStationMm'])
    width = p['ThicknessMm']
    height = p['TopElevationMm'] - p['BaseElevationMm']
    depth = real(solid[3])
    require(min(length, width, height, depth) > 0 and abs(depth-height) <= tol,
            'Invalid dimension or extrusion mismatch')
    edges = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
    require(any(all(abs(x-y) <= tol for x, y in zip(edges, order * 2))
                for order in ([width, length], [length, width])), 'Profile edge mismatch')
    for i in range(4):
        x, y = pts[i]
        u, v = pts[i-1 if i else 3]
        s, t = pts[i+1]
        require(min(edges) > 0, 'Zero profile edge')
        projection = abs((u-x)*(s-x)+(v-y)*(t-y)) / min(edges[i-1], edges[i])
        require(projection <= 2*tol + 1e-8, 'Profile is not rectangular')


    return pts[:4], solid, depth


def xyz(db, ref, kind):
    v = tuple(map(real, fields(obj(db, ref, kind)[0])))
    require(len(v) == 3, 'Expected three coordinates')
    return v


def frame(db, ref):
    if ref == '$':
        return (0., 0., 0., 1., 0.)
    origin, axis, along = obj(db, ref, 'IFCAXIS2PLACEMENT3D')
    x, y, z = xyz(db, origin, 'IFCCARTESIANPOINT')
    if axis != '$':
        u, v, w = xyz(db, axis, 'IFCDIRECTION')
        require(u == v == 0 and w > 0, 'Tilted or reversed local Z')
    a,b,c = (1.,0.,0.) if along == '$' else xyz(db, along, 'IFCDIRECTION')
    norm = math.hypot(a,b)
    require(c == 0 and norm > 0, 'Unsupported placement axis')
    return x,y,z,a/norm,b/norm


def locate(db, placement, pts, solid, depth, width):
    dx,dy,dz = xyz(db, solid[2], 'IFCDIRECTION')
    require(dx == dy == 0 and dz > 0 and placement != '$', 'Unverified extrusion or placement')
    frames = [frame(db, solid[1])]
    while placement != '$':
        require(len(frames) < 32, 'Long or cyclic placement chain')
        placement, ref = obj(db, placement, 'IFCLOCALPLACEMENT')
        require(ref != '$', 'Missing placement')
        frames.append(frame(db, ref))
    def placed(pt):
        x,y = pt
        for ox,oy,_,c,s in frames:
            x,y = ox+c*x-s*y, oy+s*x+c*y
        return x/304.8, y/304.8

    # The chosen edge direction is geometric, not an inferred station order.
    edges = [math.dist(pts[i],pts[(i+1)%4]) for i in range(4)]
    require(abs(edges[0]-edges[1]) > 0.2, 'Indeterminate panel axis')
    i = min((0,1), key=lambda j: abs(edges[j] - width))
    a,b,c,d = pts[i:]+pts[:i]
    left = placed([(u+v)/2 for u,v in zip(a,d)])
    right = placed([(u+v)/2 for u,v in zip(b,c)])
    angle = math.degrees(math.atan2(right[1]-left[1], right[0]-left[0])) % 360
    return dict(x_ft=left[0], y_ft=left[1], x2_ft=right[0], y2_ft=right[1],
                orientation=angle, top_z_ft=(math.fsum(f[2] for f in frames)+depth)/304.8)


def record(doc, clause, requirement, value, units, items):
    return dict(document=doc, clause=clause, requirement=requirement, value=value, units=units, items=items)


def read_panels(text, doc):
    db = parse(text)
    rows, register, tags, missing = [], [], set(), 0
    for ref,p in properties(db).items():
        wall = obj(db, ref, 'IFCWALL')
        tag = label(wall[2])
        require(tag and tag == tag.strip() and tag == p['PanelMark'] and tag not in tags,
                'Conflicting or duplicate panel marks')
        tags.add(tag)
        length = abs(p['EndStationMm'] - p['StartStationMm'])
        verts, solid, depth = check_shape(db,wall[6],p,0.1)
        row = dict(tag=tag, width_ft=length/304.8, thickness_in=p['ThicknessMm']/25.4,
                   height_ft=depth/304.8, s0_ft=p['StartStationMm']/304.8,
                   s1_ft=p['EndStationMm']/304.8)
        lines = {p[k] for k in ('Line','WallLine','GridLine','PanelLine') if p.get(k)}
        if len(lines) == 1:
            row['line'] = lines.pop()
        try:
            row.update(locate(db,wall[5],verts,solid,depth,length))
        except (ValueError,LookupError,ArithmeticError):
            missing += 1
        rows.append(row)
        for description, value, units in [('Station span',length,'mm'),
                                           ('Swept height',depth,'mm'),
                                           ('Profile thickness',p['ThicknessMm'],'mm')]:
            register.append(record(doc, ref+' IFCWALL', 'Measured '+description.lower(),
                                   value, units, tag))
    return rows, register, missing


def coefficients(text, doc):
    records = csv.reader(io.StringIO(text, newline=''), strict=True)
    header = next(records, [])
    names = ['patch_id','azimuth_deg','cp']
    if not set(names) <= set(header):
        return None
    require(len(set(header)) == len(header), 'Ambiguous CSV header')
    indexes = [header.index(k) for k in names]
    grid = defaultdict(dict)
    series = defaultdict(dict)
    for i,row in enumerate(records):
        require(i < 50000 and len(row) == len(header), 'Row limit or malformed CSV row')
        patch, heading, value = (row[k] for k in indexes)
        require(patch and len(patch)<=200 and patch.strip()==patch and patch.isprintable(),
                'Missing or ambiguous patch label')
        angle, cp = number(heading), number(value)
        require(0 <= angle < 360 and abs(cp) < 1e12 and angle not in series[patch],
                'Duplicate, invalid direction or unsupported coefficient')
        require(all(v.is_zero() or -100 <= v.adjusted() <= 100 for v in (angle,cp)),
                'Extreme numeric range')
        grid[angle][patch] = cp
        series[patch][angle] = cp
    require(grid and all(c.keys()==series.keys() for c in grid.values()),
            'Empty or incomplete observed patch coverage')
    peaks = []
    for key,group in series.items():
        low, high = min(group.values()), max(group.values())
        peak = max(low.copy_abs(),high.copy_abs())
        ties = sorted(a for a,v in group.items() if v.copy_abs()==peak)
        check = max(grid[a][key].copy_abs() for a in grid)
        require(peak==check and ties==sorted(a for a in grid if grid[a][key].copy_abs()==check),
                'Coefficient envelope mismatch')
        peaks.extend(dict(patch=key,cp=float(group[a]),azimuth_deg=float(a)) for a in ties)
    values = [x for row in grid.values() for x in row.values()]
    lo, hi = min(values), max(values)
    reg = [record(doc,'cp column',name,float(val),'dimensionless','Observed patches')
           for name,val in [('Observed minimum',lo),('Observed maximum',hi)]]
    notes = [f'{doc}: {len(values)} readings for {len(series)} patches at {len(grid)} observed directions. '
             f'Cp range {lo} to {hi}. Absolute peaks checked both ways, {len(peaks)-len(series)} additional tied readings. '
             'Expected direction set needs independent confirmation.']
    return grid, peaks, reg, notes


def crosscheck(rows, grid):
    panels = {r['tag']:r for r in rows}
    by_mark = defaultdict(set)
    keys = next(iter(grid.values())).keys()
    matched = {}
    for patch in keys:
        if patch in panels:
            mark,zone = patch,''
        else:
            mark,dash,zone = patch.rpartition('-')
            require(dash and mark in panels and zone, 'Unmatched pressure patch')
        by_mark[mark].add(zone)
        matched[patch] = mark
    require(by_mark.keys()==panels.keys() and all(z==next(iter(by_mark.values())) for z in by_mark.values()),
            'Unequal zone sets or incomplete panel join')
    result = [f'{len(keys)} pressure patches join to all {len(rows)} tagged panels with consistent zones.']
    if not all('x_ft' in p for p in rows):
        return result + ['No equilibrium diagnostic without verified plan positions.']
    axes = [{r['tag']:(r[k+'_ft']+r[k+'2_ft'])/2 for r in rows} for k in ('x','y')]
    coords = max(axes, key=lambda d:max(d.values())-min(d.values()))
    first, last = min(coords.values()),max(coords.values())
    if last-first <= 1e-9:
        return result + ['No distinct positions for the equilibrium diagnostic.']
    pos = {key:(coords[tag]-first)/(last-first) for key,tag in matched.items()}
    worst_f, worst_m = 0.,0.
    for column in grid.values():
        # Treat every coefficient as an equal-weight unitless load and resolve
        # reactions at 0 and 1. Recheck moments about the midpoint separately.
        loads = [(pos[key],float(c)) for key,c in column.items()]
        left = -math.fsum((1-x)*c for x,c in loads)
        right = -math.fsum(x*c for x,c in loads)
        force = math.fsum(c for _,c in loads)+left+right
        moment = math.fsum((x-.5)*c for x,c in loads)+.5*(right-left)
        worst_f, worst_m = max(worst_f,abs(force)),max(worst_m,abs(moment))
    result.append(f'Dimensionless directional load surrogate only. Equal weights at panel midpoints along '
                  f'the wider model axis, normalized to 0–1 with artificial end reactions. Over {len(grid)} directions, '
                  f'maximum absolute residuals are {worst_f:.3g} for force and {worst_m:.3g} for midpoint moment. '
                  'This checks arithmetic only. Areas, pressure scales, normals, actual supports and design loads are unresolved.')
    return result


def sources(project, notes):
    root = Path(project)
    if root.is_symlink() or not root.is_dir():
        notes.append('Project is missing or linked.')
        return
    remaining, slots, entries = 16*1024*1024, 100, 5000
    def allowed(s):
        return not s.startswith('.') and s.casefold() not in {'output','outputs'}
    def failed(_):
        notes.append('Unreadable project directory.')
    for parent, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        entries -= len(dirs)+len(files)
        if entries < 0:
            notes.append('Directory traversal limit reached.')
            return
        d = Path(parent)
        dirs[:] = sorted(n for n in dirs if allowed(n) and not (d/n).is_symlink())
        for name in sorted(files):
            f = d/name
            if not allowed(name) or f.suffix.lower() not in ('.csv','.ifc') or f.is_symlink() or not f.is_file():
                continue
            if not slots or remaining <= 0:
                notes.append('Input budget exhausted.')
                return
            slots -= 1
            doc = f.relative_to(root).as_posix()
            try:
                if f.stat().st_size > remaining:
                    notes.append(f'{doc} exceeds the remaining byte budget.')
                    continue
                with f.open('rb') as stream:
                    raw = stream.read(remaining)
                remaining -= len(raw)
                if len(raw) != f.stat().st_size:
                    notes.append(f'{doc} changed while reading.')
                    continue
                yield doc,raw.decode('utf-8-sig')
            except (OSError,UnicodeError):
                notes.append(f'{doc} could not be read as UTF-8.')


def measure(project: Path) -> dict:
    """Return input observations only. Resolve conflicting sources separately."""
    notes, panels, peaks, register = [], [], [], []
    models, tables = [], []
    for doc,text in sources(project,notes):
        try:
            if doc.lower().endswith('.ifc'):
                rows, reg, missing = read_panels(text,doc)
                models.append((rows,reg))
                notes.append(f'{doc}: {len(rows)} marked IFC walls. Four profile edges and extrusion checked '
                             'against properties using a 0.1 mm diagnostic tolerance. '
                             f'{missing} plan placements unresolved. Local model endpoints follow the geometric axis, '
                             'not surveyed station order. Orientation in degrees from +X toward +Y. '
                             '304.8 mm per foot and 25.4 mm per inch. No georeferencing applied.')
            else:
                found = coefficients(text,doc)
                if found:
                    tables.append(found)
                    notes.extend(found[3])
        except InvalidTable as exc:
            notes.append(f'{doc}: {exc}.')
        except (ValueError,LookupError,ArithmeticError,csv.Error):
            notes.append(f'{doc}: unsupported file structure.')
    if len(models)==1:
        panels, reg = models[0]
        register.extend(reg)
    else:
        notes.append(f'{len(models)} supported models. No unique panel source.')
    if len(tables)==1:
        grid, peaks, reg, _ = tables[0]
        register.extend(reg)
        if panels:
            try:
                notes.extend(crosscheck(panels,grid))
            except InvalidTable as exc:
                notes.append(str(exc)+'. Equilibrium unresolved.')
    else:
        notes.append(f'{len(tables)} supported coefficient tables. No unique source.')
    report=dict(notes=notes,panels=panels,peaks=peaks,register=register)
    if panels:
        import footprint
        outline=footprint.footprint(panels)
        if outline:
            report['footprint']=outline
            notes.append(outline['method']+f" Gross plan area {outline['area_ft2']:.4f} ft², perimeter {outline['perimeter_ft']:.4f} ft, inside corners {len(outline['concave'])}. Roof coverage and openings require separate review.")
    if panels and peaks:
        import basis
        try:
            basis.enrich(project,panels,grid,report)
        except (ValueError,ArithmeticError,LookupError,TypeError,OSError) as exc:
            report.setdefault('missing',[]).append('integration')
            notes.append('Wind integration unresolved. Check input coverage and units.')
        if report.get('loads'):
            import loadpath
            loadpath.enrich(report)
            notes[:]=[n for n in notes if not n.startswith('Dimensionless directional load surrogate')]
    return report
