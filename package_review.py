"""Early engineering calculations and file review for multi-file archive tasks.

The orchestrator runs in the serve image. The numerical and graphics tools
operate exclusively on the task side via the evaluator's normal exec request.
"""
from pathlib import Path
import json
import re
import shlex

def parse_contract(text):
    """Extract enumerated deliverables only. Do not infer an output name from examples."""
    targets=set(re.findall(r'(?<![\w.-])(output/[A-Za-z0-9_-][\w.-]{0,110}\.zip)\b',text,re.I))
    numbered=re.findall(r'(?im)^[* ]*\s*\d{1,2}[.)]\s*[*_~\x60" ]*([A-Za-z0-9_-][\w.-]{0,110}\.(?:pdf|md|dxf|xlsx))\b',text)
    if len(targets)!=1 or not 2<=len(numbered)<=32 or len(set(numbered))!=len(numbered):
        return None
    root_hints=set(re.findall(r'(?<![\w./-])(/filesystem/[-A-Za-z0-9_.]{1,130})(?=/|[\x60\s])',text))
    hints=[p for p in root_hints if not p.split('/')[-1].startswith('.')]
    return dict(target=next(iter(targets)),requested=numbered,root=hints[0] if len(hints)==1 else '')

def task_command(payload):
    """Send only trusted source and JSON. No supplied file is executed or imported."""
    files=['reactions.py','basis.py','footprint.py','sheet_audit.py','loadpath.py','measure.py','render_evidence.py','calculate_package.py']
    commands=['import sys, types, json']
    for name in files:
        code=Path(__file__).with_name(name).read_text()
        module=name[:-3]
        commands.append("m=types.ModuleType(%r);sys.modules[m.__name__]=m;exec(compile(%r,%r,'exec'),vars(m))"%(module,code,name))
    commands.append('m.run(json.loads(%r))'%json.dumps(payload,allow_nan=False))
    # Keep the isolated command below the Linux per-argument limit.
    import base64,zlib
    bundle=base64.b64encode(zlib.compress('\n'.join(commands).encode(),9))
    return 'python3 -IB -c '+shlex.quote(
        "import base64,zlib;exec(zlib.decompress(base64.b64decode(%r)))"%bundle)

async def prepare(session,review):
    config=parse_contract(session.instruction)
    if not config:
        return None
    response=await session.exec(task_command(config),min(105,session.limits.get('exec_timeout_sec',120)))
    if response.get('exit_code')!=0 or response.get('timed_out'):
        return dict(status="Early calculation unavailable. Inspect sources and write the deliverables.")
    summary=json.loads(response['output'].strip().splitlines()[-1])
    if not summary.get('created'):
        return summary
    archive=summary['archive']
    if not archive.endswith('/'+config['target']):
        raise ValueError('Unexpected path')
    plan=dict(outputs=[dict(path=archive,kind='zip',format='zip',unit='files',accept='Check members and CRC',
                 revision='unspecified',source='@task',locator='Deliverables',quote=config['target'],
                 spec=dict(members=config['requested']))],
              issues=['Numerical checks and measured geometry alone do not establish full design adequacy.'],actions=[])
    await review.register(plan)
    review.written.add(archive)
    summary['reopened']=[row['status'] for row in await review.audit()]
    # Only the automatically generated output is eligible for integrity recovery.
    if not summary.get('missing') and sorted(summary.get('files', [])) == sorted(config['requested']):
        review.remember_package(archive)
    return summary
