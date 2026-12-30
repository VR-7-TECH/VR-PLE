"""Small, deterministic IFC4 STEP writer for rectangular, axis-aligned sites.

All lengths use metres. Building positions are lower-left plan corners.
The STEP header uses a constant epoch for reproducible exports. The caller
supplies the full layout and all network data. No external reads or writes.
"""
import json
import math
import uuid


_ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$'


def _guid(parts):
    # IFC uses 22 digits, most significant first, to represent a 128-bit UUID.
    key = json.dumps(parts, ensure_ascii=True, separators=(',', ':'))
    value = uuid.uuid5(uuid.NAMESPACE_OID, 'site-layout/' + key).int
    return ''.join(_ALPHABET[(value >> n) & 63] for n in range(126, -1, -6))


def _text(value):
    # Escape STEP delimiters, including reverse solidus in JSON escape sequences.
    chars = []
    for c in value:
        n = ord(c)
        if 32 <= n <= 126 and c != '\\':
            chars.append("''" if c == "'" else c)
        elif 0xd800 <= n <= 0xdfff:
            raise ValueError('Invalid Unicode scalar')
        elif n <= 65535:
            chars.append('\\X2\\%04X\\X0\\' % n)
        else:
            chars.append('\\X4\\%08X\\X0\\' % n)
    return "'" + ''.join(chars) + "'"


def _label(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 255 or
            value.strip() != value or not value.isprintable()):
        raise ValueError('Expected a nonempty short label')
    return value


def _real(v):
    if not math.isfinite(v):
        raise ValueError('Invalid real')
    if v == 0:
        return '0.'
    m, sep, e = repr(float(v)).upper().partition('E')
    return m + ('' if '.' in m else '.') + sep + e


def _group(seq):
    return '(' + ','.join(seq) + ')'


def _network_text(networks, graph):
    def check(obj, depth):
        if depth > 40:
            raise ValueError('Network nesting too deep')
        if isinstance(obj, dict):
            for k,v in obj.items():
                if not isinstance(k, str):
                    raise ValueError('JSON keys must be strings')
                check(v, depth+1)
        elif isinstance(obj, (list,tuple)):
            for item in obj:
                check(item, depth+1)
    if not all(isinstance(v, (list,tuple,dict)) for v in (networks,graph)):
        raise ValueError('Expected network and graph collections')
    data = dict(networks=networks, graph=graph)
    check(data,0)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    if len(raw) > 4_000_000:
        raise ValueError('Network data too large')
    return _text(raw)


def render(buildings, networks, graph):
    """Return STEP bytes. A zero-height facility uses a -0.5 m to 0 m solid."""
    if not isinstance(buildings,(list,tuple)) or not 1 <= len(buildings) <= 4096:
        raise ValueError('Missing or excessive buildings')
    network_text = _network_text(networks, graph)
    data, guids, names = [], set(), set()

    def emit(kind,*args):
        ref = '#%d' % (len(data)+1)
        data.append(ref + '=IFC' + kind + _group(args) + ';')
        return ref

    def root(kind,key,name,*args):
        gid = _guid((kind,key))
        if gid in guids:
            raise ValueError('Duplicate entity identity')
        guids.add(gid)
        return emit(kind,_text(gid),'$',_text(name) if name else '$','$',*args)

    def point(*coords):
        return emit('CARTESIANPOINT',_group(map(_real,coords)))

    def axis(x,y,z):
        return emit('AXIS2PLACEMENT3D',point(x,y,z),'$','$')

    def placement(parent,x,y,z):
        return emit('LOCALPLACEMENT',parent,axis(x,y,z))

    def aggregates(parent,children,key):
        if children:
            root('RELAGGREGATES',key,None,parent,_group(children))

    def properties(target,name,key,items):
        values = [emit('PROPERTYSINGLEVALUE',_text(field),'$',value,'$')
                  for field,value in items]
        pset = root('PROPERTYSET',(name,key),name,_group(values))
        root('RELDEFINESBYPROPERTIES',(name,key),None,_group([target]),pset)

    unit = emit('SIUNIT','*','.LENGTHUNIT.','$','.METRE.')
    units = emit('UNITASSIGNMENT',_group([unit]))
    origin = axis(0,0,0)
    context = emit('GEOMETRICREPRESENTATIONCONTEXT',"$","'Model'",'3','1.E-7',origin,'$')
    project = root('PROJECT',0,'Site layout','$','$','$',_group([context]),units)
    site_pos = placement('$',0,0,0)
    site = root('SITE',0,'Site','$',site_pos,'$','$','.ELEMENT.','$','$','0.','$','$')
    aggregates(project,[site],('project',))
    properties(site,'DCD_Networks',0,[('json','IFCTEXT('+network_text+')')])
    up = emit('DIRECTION','(0.,0.,1.)')
    built = []
    total_storeys = 0
    for row in buildings:
        if not isinstance(row,dict):
            raise ValueError('Expected building record')
        key,kind = _label(row.get('id')), _label(row.get('type'))
        if key in names:
            raise ValueError('Duplicate layout identifier')
        names.add(key)
        dims = [row.get(k) for k in ('x','y','w','d','h')]
        if any(type(v) not in (int,float) or not -1e10 < v < 1e10 for v in dims):
            raise ValueError('Invalid coordinate or size')
        x,y,w,d,h = map(float,dims)
        n,phase = row.get('storeys'),row.get('phase')
        if type(n) is not int or not 0 <= n <= 4096 or type(phase) is not int:
            raise ValueError('Expected storey count and integer phase')
        total_storeys += n
        if (total_storeys > 25000 or min(w,d) <= 0 or h < 0 or (n and not h) or
                x+w <= x or y+d <= y or not -2147483648 <= phase <= 2147483647):
            raise ValueError('Invalid building dimensions, phase or storey count')

        corners = [point(0,0),point(w,0),point(w,d),point(0,d)]
        curve = emit('POLYLINE',_group(corners + corners[:1]))
        profile = emit('ARBITRARYCLOSEDPROFILEDEF','.AREA.','$',curve)
        start = origin if h else axis(0,0,-.5)
        body = emit('EXTRUDEDAREASOLID',profile,start,up,_real(h or .5))
        rep = emit('SHAPEREPRESENTATION',context,"'Body'","'SweptSolid'",_group([body]))
        shape = emit('PRODUCTDEFINITIONSHAPE','$','$',_group([rep]))
        pos = placement(site_pos,x,y,0)
        b = root('BUILDING',key,key,'$',pos,shape,'$','.ELEMENT.','$','$','$')
        built.append(b)
        attrs = [('LayoutId','IFCTEXT('+_text(key)+')'),
                 ('LayoutType','IFCTEXT('+_text(kind)+')'),
                 ('Phase','IFCINTEGER(%d)' % phase)]
        if n:
            attrs.append(('GrossFloorAreaM2','IFCREAL('+_real(w*d*n)+')'))
        properties(b,'DCD_Layout',key,attrs)
        storeys = []
        for i in range(n):
            z = h*i/n
            level = placement(pos,0,0,z)
            storeys.append(root('BUILDINGSTOREY',(key,i),'Level %d' % (i+1),
                                '$',level,'$','$','.ELEMENT.',_real(z)))
        aggregates(b,storeys,('levels',key))
    aggregates(site,built,('site',))
    header = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('Site layout'),'2;1');\n"
              "FILE_NAME('layout.ifc','1970-01-01T00:00:00',(''),(''),'VR-PLE','VR-PLE','');\n"
              "FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n")
    return (header + '\n'.join(data) + '\nENDSEC;\nEND-ISO-10303-21;\n').encode('ascii')
