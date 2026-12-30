"""Access-street search for a restricted class of two-stage campus briefs.

The program, lot, obstacles, loads, distances and prices are data. The
construction heuristic uses a south entrance, an upper service street and
two rows of rectangular parcels. It does not attempt arbitrary land planning.
"""
import itertools
import math
import re
import time
from site_geom import poly_rect, distance, segment_poly

def read_limits(text):
    """Extract only scoped clauses. A missing or ambiguous limit disables automatic export."""
    if not isinstance(text,str) or not 100 < len(text)<60000:
        raise ValueError('Brief length')
    s=' '.join(text.lower().replace('−','-').replace('–','-').split())
    n=r'(\d+(?:\.\d+)?)'
    def get(pattern):
        found=set(float(i) for i in re.findall(pattern.replace('@',n),s))
        if len(found)!=1 or not 0<min(found)<100000:
            raise ValueError('Missing or conflicting clause '+pattern)
        return found.pop()
    heights=re.findall(r'(?:building or structure|structure) shall exceed '+n+r' m\b',s)
    if not heights or min(map(float,heights))<=0:
        raise ValueError('Missing height')
    limits=dict(
        height=min(map(float,heights)),
        setback=get(r'set back (?:not less than |at least )?@ m from'),
        coverage=get(r'aggregate footprint.{0,130}?shall not exceed @ percent')/100,
        retention=get(r'stormwater retention.{0,100}?(?:not less than|at least) @ percent')/100,
        noise=get(r'(?:cumulative sound|noise) level.{0,170}?shall not exceed @ db'),
        separation=get(r'class h-1\s*\([^)]{0,96}\):\s*@ m to any occupied'),
        access=get(r'occupied and hazardous-use structures:\s*within @ m'),
        cost=get(r'weighted utility quantity.{0,180}?shall not exceed @\b'),
        cost1=get(r'phase 1 utility quantities.{0,180}?shall not exceed @\b'),
        join=get(r'joined where they lie within @ m'),
        min_segment=get(r'no drawn segment may be shorter than @ m'),
        connect=get(r'utility connections shall be drawn to within @ m'),
        entry=get(r'entrance shall be drawn to within @ m'),
        eye=get(r'viewer eye height @ m'),
        min_floor=get(r'floor-to-floor height.{0,100}?between @ m and'),
        max_floor=get(r'floor-to-floor height.{0,100}?between [0-9.]+ m and @ m'))
    if (limits['min_floor']>limits['max_floor'] or limits['height']>500 or
            max(limits['coverage'],limits['retention'])>=1):
        raise ValueError('Incompatible requirements')
    return limits

def _rect(b):
    return b['x'],b['y'],b['x']+b['w'],b['y']+b['d']

def _up(a):
    return math.ceil(a*100)/100

def _asset(r,x,y,w,d,l):
    floors=math.ceil(r.get('min_gfa_m2',0)/(w*d))
    h=min(.89*l['height'],(l['min_floor']+l['max_floor'])*.5*floors) if floors else .8*l['height']
    if r['type']=='stormwater_retention':
        h=0
    if r['type'] in ('generator_yard','cooling_plant'):
        h=min(4.5,.55*l['height'])
    return dict(id=r['id'],type=r['type'],phase=r['phase'],x=round(x,5),y=round(y,5),
                w=w,d=d,h=round(h,4),storeys=floors)

def _link(a,b):
    """Shortest span with endpoints on opposing walls, centring any shared projection."""
    left,right=[],[]
    for i in range(2):
        if a[i+2]<b[i]: p,q=a[i+2],b[i]
        elif b[i+2]<a[i]: p,q=a[i],b[i+2]
        else: p=q=(max(a[i],b[i])+min(a[i+2],b[i+2]))*.5
        left.append(p); right.append(q)
    return [left,right]

def _net(street,spine,road_w,reach,utility,b,tolerance):
    sub=next(s for s in b if s['type']=='substation')
    nodes=[v['id'] for v in b]+['UTILITY']
    edges=[]
    networks=[]
    def road(line):
        networks.append(dict(id='road'+str(len(networks)+1),type='road',phase=1,
                             width_m=road_w,geom=line))
    # Branches end at the nearest point with clearance to the design vehicle lane.
    road([[spine,0],[spine,street]])
    upper=[v for v in b if v['type'] in ('generator_yard','cooling_plant','substation') or
           v['type']=='data_hall' and v['phase']==2]
    for side in (-1,1):
        length=max([0]+[side*((v['x'] if side==1 else v['x']+v['w'])-spine) for v in upper])
        extension=length-reach*.56
        if extension>0:
            road([[spine,street],[round(spine+side*max(extension,road_w),4),street]])
    def feed(u,v,phase,kind,geom):
        name='mv'+str(len(edges)+1)
        networks.append(dict(id=name,type='mv_power',phase=phase,geom=geom))
        edges.append(dict(u=u,v=v,type=kind,via=name))
    # Collect feeders at a common physical junction just beyond the service
    # wall. Later branches need not enter an earlier-phase footprint.
    offset=min(.65,tolerance*.25)
    bus=[round(sub['x']-offset,6),round(sub['y']+sub['d']+offset,6)]
    feed('UTILITY',sub['id'],1,'utility_feed',[list(utility),bus])
    for hall in b:
        if hall['type']=='data_hall':
            feed(sub['id'],hall['id'],hall['phase'],'power_feed',_link(tuple(bus)*2,_rect(hall)))
    return networks,dict(nodes=nodes,edges=edges)

def _parcel(data):
    s=data['site']
    p=[tuple(v) for v in s['parcel']]
    if len(p)==5 and p[0]==p[-1]: p.pop()
    w,h=p[2]
    if (not 40<w<5000 or not 40<h<5000 or
        p!=[(0,0),(w,0),(w,h),(0,h)] or 0 not in s['frontage_edge'] or
        len(s['exclusions'])>12 or any(not 3<=len(e['polygon'])<=64 for e in s['exclusions'])
        or not 1<=len(s['receptors'])<=12):
        raise ValueError('Unsupported site geometry')
    supply,=[u['point'] for u in s['utility_entries'] if u['kind']=='power']
    if abs(supply[0]-w)>1e-5:
        raise ValueError('Search requires east service')
    return w,h,supply

def _program(data):
    specs={}
    for r in data['program']:
        k=(r['type'],r['phase'])
        if k in specs or not 1<=r['min_area_m2']<1e7 or not isinstance(r['id'],str):
            raise ValueError('Program record')
        specs[k]=r
    keys=[('data_hall',1),('data_hall',2)]+[(t,1) for t in
          ('substation','generator_yard','cooling_plant','berm','stormwater_retention')]
    if set(specs)!=set(keys) or len({r['id'] for r in specs.values()}|{'UTILITY'})!=len(specs)+1:
        raise ValueError('Unsupported use mix')
    return [specs[k] for k in keys]

def search(data,l,seconds=6,max_trials=1450):
    import site_checks
    deadline=time.monotonic()+seconds
    w,h,u=_parcel(data)
    a,b,s,g,c,r,p=_program(data)
    obstacles=[(t['polygon'],t['buffer_m'],t['blocks_roads']) for t in data['site']['exclusions']]
    setback=l['setback']+.6
    lane=8.  # Design choice in metres. All road lengths are charged at full width.
    apron=lane*.5+1.5
    top=h-setback
    area=lambda x:x['min_area_m2']*1.003
    def fits(v):
        x,y,X,Y=_rect(v)
        m=0.4 if v['type'] in ('berm','stormwater_retention') else setback-.2
        return (min(x,y,w-X,h-Y)>=m and
                all(poly_rect(q,(x,y,X,Y))>=gap+.2 for q,gap,_ in obstacles))
    def deck(v,ratio):
        d=_up(math.sqrt(area(v)/min(ratio,.98*v.get('aspect_max',2.))))
        return _up(area(v)/d),d
    def feasible_spines():
        axes=[]
        for i in range(18,84):
            x=round(i*w/100,4)
            margin=min([min(x,w-x)]+[segment_poly((x,0),(x,top),q)-gap
                                   for q,gap,road in obstacles if road])
            if margin>=lane/2+.3: axes.append((-margin,x))
        return [x for _,x in sorted(axes)[:9]]
    def lower(x):
        for ratio in (1.78,2.1,1.5,2.4,1.2):
            aw,ad=deck(a,ratio)
            for i in range(18,-1,-1):
                y=setback+i*min(1.8,h/190)
                hall=_asset(a,x-apron-aw,y,aw,ad,l)
                if fits(hall):
                    yield hall
                    break
    def basin(built,networks,x):
        impervious=sum(m['w']*m['d'] for m in built if m['type']!='berm')
        impervious+=sum(m['width_m']*math.dist(*m['geom']) for m in networks if m['type']=='road')
        target=max(area(p),impervious*l['retention']*1.065)
        for ratio in (1.,1.55,2.3,.65,3.2):
            d=_up(math.sqrt(target/ratio)); width=_up(target/d)
            for left in (1.,w-width-1,x+apron,x-apron-width):
                for low in (1.,h-d-1.):
                    t=_asset(p,left,low,width,d,l)
                    if (fits(t) and all(distance(_rect(t),_rect(q))>.3 for q in built)
                        and (left+width<x-lane/2 or left>x+lane/2)):
                        return t
    def layout(x,ratio,order,street_step,service_shift,front):
        bw,bd=deck(b,ratio)
        y=round(top-bd-apron-street_step,4)
        if y<h*.5: return
        rear=_asset(b,x+apron,y+apron,bw,bd,l)
        if not fits(rear): return
        # One common lane. A substation near the service edge avoids running
        # the utility through new construction in the second phase.
        sw,sd=deck(s,1.25)
        sx=x+apron+service_shift*max(0,w-setback-sw-x-apron)
        sub=_asset(s,sx,y-apron-sd,sw,sd,l)
        if not fits(sub): return
        present=[front,rear,sub]
        cursor=x-apron
        for source in order:
            depth=_up(min(top-y-apron-.05,math.sqrt(area(source)*1.9)))
            if depth<2: return
            width=_up(area(source)/depth)
            m=_asset(source,cursor-width,y+apron,width,depth,l)
            if not fits(m): return
            present.append(m)
            cursor-=width+l['separation']+1.
        # A screen parallel to the access spine casts a shadow across the
        # mechanical yard. The actual shadow is verified at both build stages.
        left=min(t['x'] for t in present[3:])
        depth=_up(max(bd*1.68,math.sqrt(area(r))))
        width=_up(max(area(r)/depth,5.))
        screen=_asset(r,left-width-1.,y+apron+bd-depth,width,depth,l)
        if not fits(screen):
            depth=bd
            width=_up(area(r)/depth)
            screen=_asset(r,left-width-1.,y+apron,width,depth,l)
        if not fits(screen): return
        present.append(screen)
        n,graph=_net(y,x,lane,l['access'],u,present,l['connect'])
        pond=basin(present,n,x)
        if not pond: return
        graph['nodes'].append(pond['id'])
        return present+[pond],n,graph
    found=None
    trials=success=0
    fronts={x:list(lower(x)) for x in feasible_spines()}
    params=itertools.product((0.,2.,4.),(.0,.28,.52,.78,.95),range(5),
                             (2.36,2.12,1.9,1.7),fronts,((g,c),(c,g)))
    for step,shift,idx,ratio,x,order in params:
        if time.monotonic()>=deadline or trials>=max_trials: break
        if idx>=len(fronts[x]): continue
        candidate=layout(x,ratio,order,step,shift,fronts[x][idx])
        if not candidate: continue
        report=site_checks.audit(data,l,*candidate)
        trials+=1
        success+=int(not report['errors'])
        # Reserve a little slack for rounding and model interpretation.
        slack=max(0.,report['peak_db']-l['noise']+.75)+sum(
            max(0.,cost/cap-.965)*20 for cost,cap in zip(report['phase_costs'],[l['cost1'],l['cost']]))
        rank=(len(set(report['errors'])),len(report['errors']),round(slack,6),round(report['phase_costs'][-1],6),
              report['peak_db'])
        if found is None or rank<found[0]:
            found=rank,candidate,report
    if not found: raise ValueError('No supported packing found')
    _,chosen,report=found
    return chosen,dict(report,candidates=trials,clear_candidates=success)
