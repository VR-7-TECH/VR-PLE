"""Build a partial calculation package from task evidence. Never copy raw source files."""
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

def choose_root(hint):
    cwd=Path.cwd().resolve()
    roots=[cwd]
    if hint and re.fullmatch(r'/filesystem/[a-zA-Z0-9_-][\w.-]*',hint):
        path=Path(hint)
        if path.resolve()==path and (path.is_relative_to(cwd) or cwd.is_relative_to(path)):
            roots.append(path)
    for root in roots:
        if root==Path('/') or not all((root/item).is_dir() and (root/item).resolve()==root/item
                                       for item in ['templates','project']):
            continue
        return root
    return None

def emit(**result):
    print(json.dumps(result,ensure_ascii=True,allow_nan=False))

def run(spec):
    import measure, sheet_audit
    import render_evidence
    root=choose_root(spec['root'])
    if not root or not re.fullmatch(r'output/[\w.-]+\.zip',spec['target'],re.I):
        return emit(created=False,status='Project and templates could not be identified safely.')
    members=spec['requested']
    if not all(re.fullmatch(r'[a-zA-Z0-9_-][\w.-]*\.(?:pdf|dxf|xlsx|md)',x,re.I) for x in members):
        return emit(created=False,status='Unsupported member set')
    path=root/spec['target']
    if path.is_symlink() or path.exists() or path.parent.is_symlink():
        return emit(created=False,status='Existing output or link preserved')
    evidence=measure.measure(root/'project')
    evidence['notes'].insert(0,'Preliminary quantities only. Structural capacity, governing combinations and connection design remain unresolved. No authorisation for construction.')
    if not (evidence.get('panels') or evidence.get('peaks')):
        return emit(created=False,status='No compatible measured data.')
    path.parent.mkdir(exist_ok=True)
    if path.parent.resolve()!=path.parent:
        return emit(created=False,status='Unexpected directory')
    with TemporaryDirectory(prefix='vr-calc-',dir=path.parent) as tmp:
        staging=Path(tmp)/'new'
        staging.mkdir()
        result=render_evidence.render(staging,root/'templates',members,evidence)
        good=[name for name in members if (staging/name).is_file() and
              not (staging/name).is_symlink() and (staging/name).stat().st_size>0]
        if not good or not any(Path(f).suffix.lower() in ('.pdf','.md') for f in good):
            return emit(created=False,status='No measurement report generated',checks=result)
        gaps=sheet_audit.audit(staging)
        archive=Path(tmp)/'package.zip' 
        with ZipFile(archive,'x',ZIP_DEFLATED) as out:
            for name in good:
                out.write(staging/name,name)
        with ZipFile(archive) as fh:
            assert fh.testzip() is None and sorted(fh.namelist())==sorted(good)
        digest=hashlib.sha256(archive.read_bytes()).hexdigest()
        os.link(archive,path)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
        raise ValueError('Changed after writing')
    emit(created=True,archive=str(path),status='Partial calculations. Review and complete independently.',
         files=good,missing=sorted(set(members)-set(good)),panels=len(evidence.get('panels',[])),
         extrema=len(evidence.get('peaks',[])),applied_loads=len(evidence.get('loads',[])),
         resultants=len(evidence.get('resultants',[])),
         missing_inputs=evidence.get('missing',[])[:12],workbook_review=gaps,
         findings=[str(t)[:230] for t in evidence.get('notes',[])[:2]])
