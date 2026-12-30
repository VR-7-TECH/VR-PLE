"""Reopen the site's deterministic IFC4 subset. No file access or evaluation.

Byte equality rejects any change to the expected export. A separate STEP reader
also traces the spatial tree, profile geometry, nested placements and typed data
to catch mistakes shared by repeated exports. This is not a general IFC parser.
"""
import json
import math
import re


_TOKEN = re.compile(r"'(?:[^']|'')*'|#[1-9]\d*|IFC[A-Z0-9_]+|[+-]?\d+(?:\.\d*(?:E[+-]?\d+)?)?|\.[A-Z0-9_]+\.|[(),=$*;]")
_ESC = re.compile(r'\\X2\\([A-F0-9]{4})\\X0\\|\\X4\\([A-F0-9]{8})\\X0\\')
_ROOT = dict(PROJECT=9,SITE=14,BUILDING=12,BUILDINGSTOREY=10,RELAGGREGATES=6,
             PROPERTYSET=5,RELDEFINESBYPROPERTIES=6)


def _need(ok):
    if not ok:
        raise ValueError('STEP mismatch')


def _read(raw):
    head,body = raw.decode('ascii').split('\nDATA;\n')
    end = '\nENDSEC;\nEND-ISO-10303-21;\n'
    _need(head.startswith('ISO-10303-21;\nHEADER;') and head.endswith("FILE_SCHEMA(('IFC4'));\nENDSEC;"))
    _need(body.endswith(end))
    db,by_type,refs,ids = {},{},set(),set()
    for line in body[:-len(end)].split('\n'):
        tokens = _TOKEN.findall(line)
        _need(len(tokens) >= 7 and ''.join(tokens) == line)
        index = 0
        def take(expected=None):
            nonlocal index
            tok = tokens[index]
            index += 1
            _need(expected is None or tok == expected)
            return tok
        def group(depth):
            _need(depth < 5)
            take('(')
            items = []
            while True:
                if tokens[index]=='(':
                    items.append(group(depth+1))
                else:
                    tok = take()
                    if tok.startswith("'"):
                        value = tok[1:-1].replace("''","'")
                        items.append(_ESC.sub(lambda m:chr(int(m[1] or m[2],16)),value))
                    elif tok.startswith('IFC'):
                        value, = group(depth+1)
                        items.append((tok,value))
                    elif tok.startswith('#'):
                        refs.add(tok)
                        items.append(tok)
                    elif tok[0] in '.$*':
                        items.append(tok)
                    else:
                        n = float(tok) if '.' in tok else int(tok)
                        _need(math.isfinite(n))
                        items.append(n)
                if tokens[index]==')':
                    take(')')
                    return items
                take(',')
        ref=take()
        take('=')
        entity=take()
        _need(ref.startswith('#') and ref not in db and entity.startswith('IFC'))
        kind=entity[3:]
        args=group(0)
        take(';')
        _need(index==len(tokens))
        if kind in _ROOT:
            _need(len(args)==_ROOT[kind] and re.fullmatch(r'[0-3][A-Za-z0-9_$]{21}',args[0]) and args[0] not in ids)
            ids.add(args[0])
        db[ref] = kind,args
        by_type.setdefault(kind,[]).append(ref)
    _need(refs <= db.keys())
    return db,by_type


def _check(raw,buildings,networks,graph):
    db,by_type = _read(raw)
    def get(ref,kind):
        label,args = db[ref]
        _need(label == kind)
        return args
    def point(key):
        xy, = get(key,'CARTESIANPOINT')
        return xy
    def position(ref):
        xyz,normal,axis = get(ref,'AXIS2PLACEMENT3D')
        _need(normal==axis=='$')
        return point(xyz)
    def placement(ref,parent,xyz):
        parent_ref,axis = get(ref,'LOCALPLACEMENT')
        _need(parent_ref==parent and position(axis)==xyz)
    project, = by_type['PROJECT']
    site, = by_type['SITE']
    p = get(project,'PROJECT')
    context, = p[7]
    unit_set, = get(p[8],'UNITASSIGNMENT')
    unit, = unit_set
    _need(get(unit,'SIUNIT')==['*','.LENGTHUNIT.','$','.METRE.'])
    _,model,dim,_,world,north = get(context,'GEOMETRICREPRESENTATIONCONTEXT')
    _need(model=='Model' and dim==3 and position(world)==[0,0,0] and north=='$')
    site_pos = get(site,'SITE')[5]
    placement(site_pos,'$',[0,0,0])
    children,props = {},{}
    for ref in by_type['RELAGGREGATES']:
        parent,items = get(ref,'RELAGGREGATES')[4:]
        _need(parent not in children and items and len(set(items))==len(items))
        children[parent] = items
    for ref in by_type['RELDEFINESBYPROPERTIES']:
        (owner,),link = get(ref,'RELDEFINESBYPROPERTIES')[4:]
        spec = get(link,'PROPERTYSET')
        _need(owner not in props)
        attrs = {}
        for prop in spec[4]:
            name,_,typed,unit = get(prop,'PROPERTYSINGLEVALUE')
            _need(name not in attrs and unit=='$')
            attrs[name] = typed
        props[owner] = spec[2],attrs
    blocks = by_type['BUILDING']
    _need(set(props)=={site,*blocks} and len(props)==len(by_type['PROPERTYSET']))
    _need(children.pop(project)==[site] and children.pop(site)==blocks and len(buildings)==len(blocks))
    name,items = props[site]
    _need(name=='DCD_Networks' and set(items)=={'json'})
    typ,text = items['json']
    expected = dict(networks=networks,graph=graph)
    _need(typ=='IFCTEXT' and json.dumps(json.loads(text),sort_keys=True,allow_nan=False)==
          json.dumps(expected,sort_keys=True,allow_nan=False))
    levels = []
    seen = set()
    for key,row in zip(blocks,buildings):
        b = get(key,'BUILDING')
        name,n,h = row['id'],row['storeys'],row['h']
        w,d = row['w'],row['d']
        _need(b[2]==name and name not in seen)
        seen.add(name)
        placement(b[5],site_pos,[row['x'],row['y'],0])
        expected = dict(LayoutId=('IFCTEXT',name),LayoutType=('IFCTEXT',row['type']),
                        Phase=('IFCINTEGER',row['phase']))
        if n:
            expected['GrossFloorAreaM2'] = ('IFCREAL',float(w)*d*n)
        _need(props[key]==('DCD_Layout',expected))
        shape, = get(b[6],'PRODUCTDEFINITIONSHAPE')[2]
        ctx,role,kind,(solid,) = get(shape,'SHAPEREPRESENTATION')
        _need(ctx==context and role=='Body' and kind=='SweptSolid')
        profile,axis,up,height = get(solid,'EXTRUDEDAREASOLID')
        _need(get(up,'DIRECTION')==[[0,0,1]] and height==(h or .5))
        _need(position(axis)==[0,0,0 if h else -.5])
        mode,_,poly = get(profile,'ARBITRARYCLOSEDPROFILEDEF')
        ids, = get(poly,'POLYLINE')
        _need(mode=='.AREA.' and len(ids)==5 and ids[0]==ids[-1])
        _need([point(v) for v in ids]==[[0,0],[w,0],[w,d],[0,d],[0,0]])
        storeys = children.pop(key,[])
        _need(len(storeys)==n)
        for i,level in enumerate(storeys):
            st = get(level,'BUILDINGSTOREY')
            z = float(h)*i/n
            placement(st[5],b[5],[0,0,z])
            _need(st[9]==z)
            levels.append(level)
    _need(not children and by_type.get('BUILDINGSTOREY',[])==levels)


def verify(raw,buildings,networks,graph):
    """Only accept an untouched, semantically consistent export of these inputs."""
    import site_ifc
    try:
        if type(raw) is not bytes or raw != site_ifc.render(buildings,networks,graph):
            return False
        _check(raw,buildings,networks,graph)
        return True
    except (ValueError, TypeError, LookupError, ArithmeticError, RecursionError):
        return False
