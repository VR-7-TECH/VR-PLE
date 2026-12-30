"""Conservative, deterministic two-phase checks on rectangular layout models.

The caller supplies all limits, weights and design data. Distances use metres.
This is a model consistency check only. It does not certify a real facility.
"""
from collections import Counter
from math import dist, fsum, isfinite, log10
import site_geom as g

_E = 1e-7
_OPEN = {'berm','stormwater_retention'}
_GEN = 'generator_yard'


def _num(x):
    if type(x) not in (float,int) or not isfinite(x):
        raise ValueError('Invalid number')
    return x


def _pt(p):
    x,y=p
    return _num(x),_num(y)


def _edge(p,r):
    if g.point_rect(p,r):
        return g.point_rect(p,r)
    x,y=p
    return min(x-r[0],r[2]-x,y-r[1],r[3]-y)


def _close(a,b,join):
    return any(g._segments(p,q,s,t)<=join+_E for p,q in a for s,t in b)


def _sound(site,lim,active,boxes,prog,errors):
    peak=None
    for rec in site.get('receptors',[]):
        pt=_pt(rec['point'])
        eye=(*pt,lim['eye'])
        receiver=(*pt,1.5)
        power=[]
        for k,b in active.items():
            level=prog[k].get('sound_power_db')
            if level is None and b['type']!=_GEN:
                continue
            x,y,u,v=boxes[k]
            source=((x+u)/2,(y+v)/2,max(2.,b['h']))
            screens=[(boxes[j],a['h']) for j,a in active.items() if j!=k and a['h']>0]
            def blocked(start):
                return any(g.blocks(start,source,r,h) for r,h in screens)
            residential=rec.get('kind','residential') in ('residential','residential_receptor')
            if b['type']==_GEN and residential and not blocked(eye):
                errors.add('screen')
            if level is not None:
                db=_num(level)-20*log10(dist(receiver,source))-11
                power.append(db-(10 if blocked(receiver) else 0))
        if power:
            high=max(power)
            total=high+10*log10(fsum(10**((v-high)/10) for v in power))
            if total>lim['noise']+_E:
                errors.add('noise')
            peak=total if peak is None else max(peak,total)
    return peak


def _topology(site,lim,builds,boxes,cables,graph,errors):
    nodes=graph['nodes']
    if len(set(nodes))!=len(nodes) or set(nodes)!=set(builds)|{'UTILITY'}:
        errors.add('nodes')
    entries=[_pt(u['point']) for u in site.get('utility_entries',[]) if u['kind']=='power']
    served,used,spans=Counter(),Counter(),[]
    for e in graph['edges']:
        u,v,via=e['u'],e['v'],e['via']
        if via not in cables or v not in builds:
            errors.add('feed')
            continue
        b=builds[v]
        n,segments=cables[via]
        start,end=segments[0][0],segments[-1][1]
        used[via]+=1
        if e['type']=='utility_feed' and u=='UTILITY' and b['type']=='substation':
            if not any(dist(start,point)<=lim['entry']+_E for point in entries):
                errors.add('entry')
            if entries:
                spans.append((b['phase'],min(g.point_rect(point,boxes[v]) for point in entries)))
        elif (e['type']=='power_feed' and b['type']=='data_hall' and u in builds
              and builds[u]['type']=='substation'):
            if builds[u]['phase']>n['phase']:
                errors.add('feed_phase')
            if _edge(start,boxes[u])>lim['connect']+_E:
                errors.add('connect')
            spans.append((b['phase'],g.distance(boxes[u],boxes[v])))
        else:
            errors.add('feed')
            continue
        if n['phase']>b['phase']:
            errors.add('feed_phase')
        if _edge(end,boxes[v])>lim['connect']+_E:
            errors.add('connect')
        served[v]+=1
    required={k:1 for k,b in builds.items() if b['type'] in ('data_hall','substation')}
    if served!=required or used!={k:1 for k in cables}:
        errors.add('feed_count')
    return spans


def _audit(data,lim,buildings,networks,graph):
    errors=set()
    site=data['site']
    prog={p['id']:p for p in data['program']}
    builds={b['id']:b for b in buildings}
    if (not builds or len(builds)!=len(buildings) or len(prog)!=len(data['program'])
        or prog.keys()!=builds.keys() or 'UTILITY' in builds):
        raise ValueError('Invalid program')
    if any(_num(lim[k])<0 for k in ('setback','separation','access','height','min_floor','max_floor',
             'coverage','retention','eye','cost','cost1','join','connect','entry','min_segment')):
        raise ValueError('Invalid limit')
    _num(lim['noise'])
    parcel=[_pt(p) for p in site['parcel']]
    if parcel and parcel[-1]==parcel[0]:
        parcel.pop()
    xs,ys=zip(*parcel)
    west,east,south,north=min(xs),max(xs),min(ys),max(ys)
    area=(east-west)*(north-south)
    if (area<=0 or len(parcel)!=4 or len(set(parcel))!=4 or
        any(x!=u and y!=v for (x,y),(u,v) in zip(parcel,parcel[1:]+parcel[:1]))):
        raise ValueError('Not a rectangle')
    frontage=[(parcel[i],parcel[(i+1)%4]) for i in site.get('frontage_edge',range(4))
              if parcel[i][1]==parcel[(i+1)%4][1]==south]
    hazards=[]
    for e in site.get('exclusions',[]):
        polygon=[_pt(p) for p in e['polygon']]
        margin=_num(e['buffer_m'])
        if margin<0 or len(polygon)<3:
            raise ValueError('Invalid exclusion')
        hazards.append((polygon,margin,e['blocks_roads']))
    boxes={}
    for k,b in builds.items():
        spec=prog[k]
        kind=b['type']
        if (kind!=spec['type'] or b['phase']!=spec['phase'] or
                type(b['phase']) is not int or b['phase'] not in (1,2)):
            errors.add('program')
        x,y,w,d,h=[_num(b[key]) for key in ('x','y','w','d','h')]
        n=b['storeys']
        if min(w,d)<=0 or h<0 or type(n) is not int or n<0:
            raise ValueError('Invalid dimension')
        box=x,y,x+w,y+d
        if min(x-west,y-south,east-box[2],north-box[3])<(0 if kind in _OPEN else lim['setback'])-_E:
            errors.add('setback')
        if w*d+_E<_num(spec['min_area_m2']):
            errors.add('area')
        if 'aspect_max' in spec and max(w/d,d/w)>_num(spec['aspect_max'])+_E:
            errors.add('aspect')
        if h>lim['height']+_E:
            errors.add('height')
        if (n and not lim['min_floor']-_E<=h/n<=lim['max_floor']+_E):
            errors.add('floor')
        if w*d*n+_E<_num(spec.get('min_gfa_m2',0)):
            errors.add('gfa')
        for j,other in boxes.items():
            if min(box[2],other[2])-max(x,other[0])>_E and min(box[3],other[3])-max(y,other[1])>_E:
                errors.add('overlap')
            both={kind,builds[j]['type']}
            if (_GEN in both and len(both)==2 and both.isdisjoint(_OPEN)
                    and g.distance(box,other)<lim['separation']-_E):
                errors.add('separation')
        boxes[k]=box
        for poly,buffer,_ in hazards:
            if g.poly_rect(poly,box)<max(_E,buffer-_E):
                errors.add('exclusion')

    weights=data['objective']['weights']
    road_rate=_num(weights['road_length'])
    mv_rate=_num(weights['mv_cable_length'])
    roads,cables={},{}
    lengths={}
    for n in networks:
        k=n['id']
        if (k in lengths or type(n['phase']) is not int or n['phase'] not in (1,2)
                or n['type'] not in ('road','mv_power')):
            raise ValueError('Invalid network')
        pts=[_pt(pt) for pt in n['geom']]
        seg=list(zip(pts,pts[1:]))
        if not seg:
            raise ValueError('No segments')
        if any(not west-_E<=x<=east+_E or not south-_E<=y<=north+_E for x,y in pts):
            errors.add('route_bounds')
        lengths[k]=fsum(dist(a,b) for a,b in seg)
        if any(dist(a,b)<max(_E,lim['min_segment']-_E) for a,b in seg):
            errors.add('segment')
        if n['type']=='road':
            width=_num(n['width_m'])
            if width<=0:
                raise ValueError('Invalid road width')
            roads[k]=(n,seg)
            if any(g.segment_rect(a,b,r)<width/2-_E for r in boxes.values() for a,b in seg):
                errors.add('road_overlap')
            for poly,buffer,blocks in hazards:
                if blocks and any(g.segment_poly(a,b,poly)<buffer+width/2-_E for a,b in seg):
                    errors.add('road_exclusion')
        else:
            cables[k]=(n,seg)
            for j,b in builds.items():
                if b['phase']!=n['phase'] and b['type'] not in _OPEN:
                    if any(g.blocks((*a,1.),(*z,1.),boxes[j],2.) for a,z in seg):
                        errors.add('cross_phase')
    spans=_topology(site,lim,builds,boxes,cables,graph,errors)
    costs,peaks=[],[]
    for phase in (1,2):
        active={k:b for k,b in builds.items() if b['phase']<=phase}
        paths={k:seg for k,(n,seg) in roads.items() if n['phase']<=phase}
        reached={k for k,seg in paths.items() if _close(seg,frontage,lim['join'])}
        queue=list(reached)
        while queue:
            here=queue.pop()
            for j in paths.keys()-reached:
                if _close(paths[here],paths[j],lim['join']):
                    reached.add(j)
                    queue.append(j)
        if reached!=paths.keys():
            errors.add('road_join')
        for k,b in active.items():
            if b['type'] not in _OPEN and not any(g.segment_rect(a,z,boxes[k])<=lim['access']+_E
                                                  for j in reached for a,z in paths[j]):
                errors.add('access')
        roof=fsum(b['w']*b['d'] for b in active.values() if b['type'] not in _OPEN)
        paved=fsum(roads[k][0]['width_m']*lengths[k] for k in paths)
        storage=fsum(b['w']*b['d'] for b in active.values() if b['type']=='stormwater_retention')
        if roof>area*lim['coverage']+_E:
            errors.add('coverage')
        if storage+_E<(roof+paved)*lim['retention']:
            errors.add('retention')
        mv=fsum(lengths[k] for k,(n,_) in cables.items() if n['phase']<=phase)
        if mv+_E<max((s for stage,s in spans if stage<=phase),default=0.):
            errors.add('mv_length'+str(phase))
        cost=road_rate*fsum(lengths[k] for k in paths)+mv_rate*mv
        costs.append(cost)
        if cost>lim['cost1' if phase==1 else 'cost']+_E:
            errors.add('cost'+str(phase))
        peak=_sound(site,lim,active,boxes,prog,errors)
        if peak is not None:
            peaks.append(peak)
    return dict(errors=sorted(errors), phase_costs=costs, peak_db=max(peaks,default=0.))


def audit(data,limits,buildings,networks,graph):
    """Return distinct failure categories, cumulative costs and worst receptor level."""
    try:
        return _audit(data,limits,buildings,networks,graph)
    except (ValueError,TypeError,LookupError,ArithmeticError,AttributeError):
        return dict(errors=['invalid'],phase_costs=[0.,0.],peak_db=0.)
