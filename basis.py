"""Identify cited inputs for a narrow, explicitly specified wind model.

Run in the task container. Numeric inputs, including pressure equation constants,
band names and load cases, come from the supplied documents. No eval() of text.
"""
import os
import re
import math
from pathlib import Path

# N is only used before a required operator, a unit or a checked terminator.
# Plain digits, decimal points and e/E are supported. No guessing units,
# percentages, intervals, ambiguous punctuation or implicit arithmetic.
N=r'([-+]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)'
END=r'(?=$|[.;](?:\s|$)|,\s+(?=(?:Kd|Kzt)\s*=))'
SITE_END=r'(?:\s+for\s+all\s+(?:directions|azimuths))?'+END
START={
    'kzt':r'\bKzt\s*=', 'kd':r'\bKd\s*=',
    'torsion factor':r'\bline loads factored by\b',
    'ke_exp':r'\bKe\s*=\s*exp\s*\(', 'scale':r'\bq\(z\)\s*=',
    'exposure':r'\bKz\(z\)\s*=', 'v':r'\bbasic wind speed\s+V\b',
    'asd':r'\bload combination\b', 'h':r'\btop of deck bearing is\b',
    'screen':r'\btop of panel is\b', 'zg':r'\bfinished floor [^.]{0,75}?elevation\b',
}


def representable(token):
    if len(token)>80:
        return False
    value=float(token)
    if not math.isfinite(value):
        return False
    if value==0:
        return not re.search('[1-9]',token.lower().split('e')[0])
    return 1e-100 <= abs(value) <= 1e100

IGNORE=re.I
EXCLUDE=re.compile(r'superseded|obsolete|(?:^|[/_ .-])(?:archive|archived|draft|withdrawn)(?:$|[/_ .-])',IGNORE)


def documents(project):
    try:
        import pymupdf as fitz
    except ImportError:
        return
    root=Path(project)
    if root.is_symlink() or not root.is_dir():
        return
    budget=28*1024*1024
    slots=150
    for parent,dirs,files in os.walk(root,followlinks=False):
        d=Path(parent)
        dirs[:]=sorted(n for n in dirs if not n.startswith('.') and not EXCLUDE.search(n)
                       and n.lower() not in ('output','outputs') and not (d/n).is_symlink())
        for n in sorted(files):
            f=d/n
            if (n.startswith('.') or f.suffix.lower()!='.pdf' or EXCLUDE.search(n)
                    or f.is_symlink() or not f.is_file()):
                continue
            slots-=1
            if slots<0:
                return
            try:
                size=f.stat().st_size
                if size>min(budget,6*1024*1024):
                    continue
                budget-=size
                with fitz.open(str(f)) as src:
                    if src.needs_pass or not 1<=len(src)<=60:
                        continue
                    text='\n'.join(page.get_text()[:20000] for page in src)
                if re.search(r'(?:\(superseded\)|^\s*(?:superseded|withdrawn)\b)',text[:350],re.I|re.M):
                    continue
                yield n,text
            except (RuntimeError,OSError,ValueError,TypeError):
                continue


def clauses(name,text):
    head=re.match(r'([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+)(?=[_. ])',name)
    code=head[1] if head else Path(name).stem
    # Keep section IDs attached to the rows where the actual parameter appears.
    text=text.replace('−','-').replace('²','^2').replace('×','*').replace('·','*')
    text=re.sub(r'(?m)^.{0,100}\bpage\s+\d+\s*$','',text,flags=re.I)
    hits=list(re.finditer(r'(?m)^\s*(\d{1,2}(?:\.\d{1,2})*)\.?[ \t]+(?=[A-Za-z])',text))
    for j,m in enumerate(hits):
        t=text[m.end():hits[j+1].start() if j+1<len(hits) else len(text)]
        yield code,m[1],' '.join(t.split())


def extract(docs):
    sections=[row for name,text in docs if not EXCLUDE.search(name) for row in clauses(name,text)]
    values,refs,ledger,missing={},{},[],[]
    def unique(label,pattern,context=None):
        rows=[]
        for doc,c,t in sections:
            if context and not re.search(context,t,IGNORE):
                continue
            matches=list(re.finditer(pattern,t,IGNORE))
            starts=[m.start() for m in re.finditer(START[label],t,IGNORE)]
            if [m.start() for m in matches]!=starts:
                # A valid declaration must not hide an unparseable rival.
                missing.append(label)
                return None
            for m in matches:
                if not all(representable(v) for v in m.groups()):
                    missing.append(label)
                    return None
                rows.append((doc,c,m.groups()))
        if len(rows)!=1:
            missing.append(label)
            return None
        return rows[0]
    def add(key,val,origin,req,unit,items='Wind'):
        doc,c=origin[:2]
        values[key]=val
        refs[key]=f'{doc} §{c}'
        ledger.append(dict(document=doc,clause=c,requirement=req,value=val,units=unit,items=items))
    def param(key,pat,req,unit,context=None):
        row=unique(key,pat,context)
        if row:
            add(key,float(row[2][0]),row,req,unit)
    param('kzt',r'\bKzt\s*=\s*'+N+SITE_END,r'Site topographic multiplier','ratio',
          r'(?:all azimuths|whole [^.;]{0,80}footprint|all directions)(?!.*superseded)')
    param('v',r'basic wind speed\s+V\s*(?:=|is)?\s*'+N+r'\s*mph'+END,'Basic wind speed','mph')
    param('zg',r'finished floor [^.]{0,75}?elevation\s*'+N+r'\s*ft above sea level'+END,'Site reference elevation','ft')
    param('h',r'top of deck bearing is\s*'+N+r'\s*ft above finished floor'+END,'Deck elevation above floor','ft')
    param('screen',r'top of panel is\s*'+N+r'\s*ft above finished floor'+END,'Screen top elevation','ft',
          r'between\s+x\s*=')
    param('asd',r'load combination\s*'+N+r'\s*W'+END,'Wind multiplier for ASD','ratio')
    param('ke_exp',r'Ke\s*=\s*exp\s*\(\s*'+N+r'\s*\*\s*zg\s*\)'+END,'Ground elevation exponential coefficient','1/ft')
    param('kd',r'\bKd\s*=\s*'+N+END,'Directionality factor','ratio')
    param('scale',r'q\(z\)\s*=\s*'+N+r'\s*\*\s*Kz\(z\)\s*\*\s*Kzt\s*\*\s*Kd\s*\*\s*Ke\s*\*\s*V\s*\^\s*2'+END,'Velocity pressure conversion','psf/(mph)^2')
    row=unique('exposure',r'Kz\(z\)\s*=\s*'+N+r'\s*\*\s*\(\s*z\s*/\s*'+N+r'\s*\)\s*\^\s*\(\s*'+N+r'\s*/\s*'+N+r'\s*\)\s*,\s*z not taken less than\s*'+N+r'\s*ft'+END)
    if row:
        a,b,c,d,e=map(float,row[2])
        if b>0 and d>0:
            add('kz_scale',a,row,'Exposure multiplier','ratio')
            add('zg_ref',b,row,'Exposure reference height','ft')
            add('zmin',e,row,'Lower bound on exposure height','ft')
            values['exponent']=c/d
        else:
            missing.append('exposure')
    bands={}
    parapet=None
    for doc,c,t in sections:
        parts=re.findall(r'\b([a-zA-Z]+\d+)\s*=\s*'+N+r'\s*to\s*'+N+r'\s*ft(?=$|[.;](?:\s|$)|,\s+[A-Za-z]+[0-9]+\s*=|\s+and\s+[A-Za-z]+[0-9]+\s*=)',t)
        pp=re.search(r'band identified\s+([A-Za-z0-9]+)\s+is the parapet',t,IGNORE)
        if not pp:
            continue
        labels=re.findall(r'\b([a-zA-Z]+[0-9]+)\s*=',t)
        if not parts or [p[0] for p in parts]!=labels or not all(
                representable(v) for p in parts for v in p[1:]):
            missing.append('invalid band limits')
            continue
        if bands or len({s[0] for s in parts})!=len(parts):
            missing.append('ambiguous band definition')
            break
        parapet=pp[1]
        for zone,lo,hi in parts:
            bands[zone]=(float(lo),float(hi))
            add('upper_'+zone,float(hi),(doc,c),'Upper elevation of pressure band','ft',zone)
    if not bands:
        missing.append('bands')
    tf=unique('torsion factor',r'\bline loads factored by\s*'+N+END)
    if tf:
        add('torsion',float(tf[2][0]),tf,'Torsional case pressure factor','ratio')
    cases=[]
    for doc,c,t in sections:
        for sid,angle,mode in re.findall(r'\b([A-Za-z]+\d+)\s+(\d{1,3})\s+deg\s+\([A-Za-z]+\)\s+\d+\s*-\s*(full pressure|torsional)\b',t,IGNORE):
            if mode.lower()=='full pressure' or tf:
                cases.append(dict(id=sid,angle=int(angle),factor=1. if mode.lower()=='full pressure' else values['torsion']))
    if not cases or len({x['id'] for x in cases})!=len(cases):
        missing.append('scenarios')
    # The closed-form transfer requires the evidence to specify both pressure
    # references, a gross-area convention and the same support idealization.
    for key,pat,desc,unit in [
        ('wall_ref',r'\bp\s*=\s*q_h\s*\*\s*Cp'+END,'Wall pressure uses the mean roof reference','q_h'),
        ('parapet_ref',r'\bp\s*=\s*q_p\s*\*\s*GCpn'+END,'Parapet pressure uses the panel top reference','q_p'),
        ('gross',r'pressures act on the gross wall area','Projected area includes wall openings','gross'),
        ('transfer',r'R_roof\s*=\s*p\s*\*\s*A\s*\*\s*z\s*/\s*h'+END,'Transfer to the deck uses the elevation lever arm','z/h'),
        ('inward',r'line load acts along the wall.s inward normal','Positive load points toward the interior','inward')]:
        rows=[(doc,c) for doc,c,t in sections if re.search(pat,t,IGNORE)]
        if not rows:
            missing.append(key)
            continue
        if key in ('wall_ref','parapet_ref'):
            expected='cp' if key=='wall_ref' else 'gcpn'
            formulas=[(ref.lower(),cp.lower()) for doc,c,t in sections
                      for ref,cp in re.findall(r'\bp\s*=\s*(q_\w+)\s*\*\s*(\w+)',t,IGNORE)]
            if any(ref!=unit.lower() for ref,cp in formulas if cp==expected):
                missing.append(key+'_conflict')
                continue
        # Attach the same convention to all corroborating sources. Preserve
        # source identity and never collapse an independent numeric conflict.
        for origin in sorted(set(rows)):
            add(key,unit,origin,desc,'convention')
    return values,refs,ledger,missing,bands,parapet,cases


def enrich(project,panels,grid,report):
    import reactions
    vals,refs,register,missing,bands,parapet,cases=extract(documents(project))
    if not register:
        return
    report['missing']=missing
    report['register']=register
    report['basis']=[]
    def basis(item,v,cite):
        report['basis'].append(dict(item=item,value=v,source=cite))
    for k,out in [('kzt','Kzt'),('screen','screen_wall_top_ft'),('asd','asd_combination')]:
        if k in vals:
            basis(out,f"{vals[k]:g}W" if k=='asd' else vals[k],refs[k])
    if 'screen' in vals and not any(abs(p.get('top_z_ft',-1)-vals['screen'])<1e-3 for p in panels):
        missing.append('screen discrepancy')
    if any(k!='screen' for k in missing):
        report['notes'].append('Calculation held for missing or conflicting evidence in '+', '.join(missing))
        return
    if set(grid)!={s['angle'] for s in cases if s['factor']==1.}:
        report['missing'].append('directions')
        return
    result=reactions.solve(panels,grid,bands,parapet,cases,vals)
    basis('Ke',result['ke'],refs['ke_exp']+' and '+refs['zg'])
    basis('q_h_psf',result['qh'],' / '.join(dict.fromkeys(refs[k] for k in ('scale','v','kzt','zg','h'))))
    report['loads']=result['rows']
    report['notes'] += [
        f"Wind basis from issued parameters. V = {vals['v']:g} mph, site reference = {vals['zg']:g} ft, deck height = {vals['h']:g} ft. The site study controls the topographic multiplier. Archived values were excluded.",
        "Pressure at elevation z uses the specified exposure power law, site factors and speed squared. Wall bands use mean roof pressure. Parapets use pressure at the panel top. Gross panel area includes openings.",
        f"ASD applied line loads use {vals['asd']:g} times the signed pressure resultant transferred to the roof, including any stated case reduction, divided by the measured length of the line. Positive is inward. Roof fraction = band midpoint height / deck height. Each direction uses simultaneous coefficients. Peak envelopes are separate.",
        f"Maximum normalized panel force and moment residual = {result['residual']:.4g}. Torsional loads include the pressure reduction only. Applied twist, lateral stiffness, redistribution, supports, drift and capacity remain unverified."
    ]
