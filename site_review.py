"""Recognized IFC task format, conservative draft creation and byte review."""
import asyncio
import json
import re
import site_plan,site_ifc,site_reopen,site_checks

OUT='submission/model.ifc'
SOURCE='agent_view.json'
CONTRACT='docs/ifc_contract.md'

def supported(text):
    return all(t in text for t in (SOURCE,CONTRACT,OUT,'DCD_Networks','IFC4')) and (
        'empty site' in text.lower() and 'residential' in text.lower() or
        'empty site' in text.lower() and 'noise' in text.lower())

def compute(data):
    if (data.get('protocol',{}).get('deliverable')!=OUT or
        'DCD_Layout' not in data['output_schema']['buildings']):
        raise ValueError('IFC contract mismatch')
    limits=site_plan.read_limits(data['brief_document'])
    chosen,report=site_plan.search(data,limits,seconds=14)
    raw=site_ifc.render(*chosen)
    if not site_reopen.verify(raw,*chosen):
        raise ValueError('STEP mismatch')
    return raw,chosen,limits,report

async def prepare(session,review):
    if not supported(session.instruction): return None
    source=await session.read_file(SOURCE)
    contract=await session.read_file(CONTRACT)
    template=await session.read_file(OUT)
    if (len(source)>180000 or not 0<len(template)<24000 or
        b'ISO-10303-21;' not in template or b'IFCSITE(' not in template.upper() or
        re.search(rb'IFC(?:BUILDING|PRODUCT|WALL|SLAB|PROXY|EXTRUDEDAREASOLID)\s*\(',template,re.I) or
        not all(key in contract for key in [b'DCD_Layout',b'GrossFloorAreaM2',b'DCD_Networks'])):
        return None
    data=json.loads(source)
    raw,chosen,limits,report=await asyncio.to_thread(compute,data)
    if (await session.read_file(OUT)!=template or await session.read_file(SOURCE)!=source or
            await session.read_file(CONTRACT)!=contract):
        return dict(status='Source or starter changed. Draft withheld.')
    spec=dict(path=OUT,kind='site',format='IFC4',unit='m',accept='Reopen solids, storeys and network, review both phases',
              revision='current',source='@task',locator='IFC',quote=OUT,evidence=dict(input=SOURCE,contract=CONTRACT))
    await review.register(dict(outputs=[spec],issues=[],actions=[]))
    if review.evidence[SOURCE]!=source or review.evidence[CONTRACT]!=contract:
        raise ValueError('Changed evidence')
    review.site=(chosen,limits)
    await session.write_file(OUT,raw)
    review.written.add(OUT)
    rows=await review.audit()
    return dict(path=OUT,bytes=len(raw),structures=len(chosen[0]),networks=len(chosen[1]),
                checks=report,local_only=True,reopened=all(r['status']=='pass' for r in rows),
                assumptions='Rectangular buildings. South access, 8 m lanes. Common electrical junction. Verify interpretation against brief.')

def inspect(raw,data,record):
    if not record:
        return [dict(item='IFC',status='unknown',reason='No geometry on record')]
    chosen,limits=record
    if not site_reopen.verify(raw,*chosen):
        return [dict(item='IFC',status='unknown',reason='STEP or design changed since measured candidate')]
    result=site_checks.audit(data,limits,*chosen)
    if result['errors']:
        return [dict(item='IFC',status='fail',reason=key) for key in result['errors']]
    return [dict(item='IFC',status='pass',reason='Generated geometry, networks and registered local phase checks only',
                 measured=result['phase_costs'][-1])]
