"""Evidence and snapshots exist only for this task, in memory."""
import ast
import io
import json
import posixpath
import zipfile
from decimal import Decimal
from pathlib import PurePosixPath

import clearance
import inspectors
import numeric
from taskbridge import TaskError


def finding(item, reason, status="unknown", **extra):
    return dict(item=item, status=status, reason=reason, **extra)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def one_path(p):
    require(isinstance(p, str) and p and p.strip() == p and "\x00" not in p
            and ".." not in PurePosixPath(p).parts and posixpath.normpath(p) == p,
            "provide an exact file path without traversal")
    return p


def raw_checks(kind, raw, spec, source):
    """Format checks aren't a substitute for semantic verification."""
    if kind == "text":
        expected = spec["exact"]
        require(isinstance(expected,str) and expected and expected in source,
                "exact text is absent from source")
        observed = raw.decode()
        return [dict(item="exact text", measured=observed[:256], required=expected,
                     status="pass" if observed == expected else "fail")]
    if kind == "python":
        ast.parse(raw)
    elif kind == "zip":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files = z.infolist()
            require(files and len(files)<=2000 and len(set(z.namelist()))==len(files),
                    "empty, ambiguous or oversized archive")
            require(sum(f.file_size for f in files) <= 32<<20, "unpacked archive too large")
            for member in files:
                require(not member.filename.startswith(("/", "\\")) and
                        ".." not in member.filename.replace("\\","/").split("/") and
                        (member.external_attr >> 28) != 10, "unsafe member")
            require(z.testzip() is None, "archive checksum error")
            missing = set(spec.get("members", []))-set(z.namelist())
            if missing:
                return [finding("archive", "missing members", "fail", required=sorted(missing))]
    elif kind == "pdf":
        require(raw.startswith(b'%PDF-') and b'%%EOF' in raw[-1024:], "PDF envelope invalid")
    return [finding(kind, "file present but substantive checks require a separate review")]


class Review:
    def __init__(self,session):
        self.s = session
        self.plan = None
        self.evidence = {}
        self.best = None
        self.rows = []
        self.restored = False
        self.written = set()
        self.last = "No exported files checked yet."

    def summary(self):
        paths = sorted(self.written)
        if self.plan:
            paths = sorted(set(paths) | {d["path"] for d in self.plan["outputs"]})
        return ("Output paths (planned or written): " + (", ".join(paths) or "none recorded") +
                ". " + self.last + " Only registered properties were checked.")

    async def _source(self,p):
        if p=="@task":
            return self.s.instruction.encode()
        return await self.s.read_file(one_path(p))

    async def register(self,plan):
        require(self.plan is None,"contract already frozen")
        require(isinstance(plan,dict) and isinstance(plan.get("outputs"),list) and
                0 < len(plan["outputs"]) <= 32,"list 1 to 32 output files")
        paths = [one_path(o["path"]) for o in plan["outputs"]]
        def abs_path(p):
            return posixpath.normpath(posixpath.join(self.s.workdir,p))
        out_set = set(map(abs_path,paths))
        require(len(out_set)==len(paths),"duplicate output")
        require(all(isinstance(plan.get(k),list) and all(isinstance(v,str) and v for v in plan[k])
                    for k in ("issues","actions")), "list open issues and required app actions")
        frozen = {}
        for o in plan["outputs"]:
            require(all(isinstance(o.get(k),str) and o[k].strip()
                        for k in ("format","kind","revision","source","locator","unit","accept")),
                    "output metadata is incomplete")
            require(isinstance(o.get("spec",{}),dict), "invalid check specification")
            require(isinstance(o.get("evidence",{}),dict),"evidence must map locators to sources")
            for p in [o["source"],*o.get("evidence",{}).values(),o.get("template")]:
                if p is None or p in frozen:
                    continue
                require(p=="@task" or abs_path(p) not in out_set,"source must be independent of output")
                frozen[p] = await self._source(p)
                require(sum(map(len,frozen.values()))<=32<<20,"source budget exceeded")
            if o["kind"]!="clearance":
                quote=o.get("quote")
                require(isinstance(quote,str) and quote.strip() and quote.encode() in frozen[o["source"]],
                        "cannot find exact source excerpt")
        if plan.get("objective"):
            obj=plan["objective"]
            require(obj["path"] in paths and obj["sense"] in ("min","max")
                    and obj["item"] and obj["quote"].strip() and obj["quote"] in self.s.instruction,
                    "objective must cite instruction and identify one checked measurement")
        self.plan,self.evidence=plan,frozen
        self.last="Contract recorded. Verification pending."
        return "Frozen. Produce each deliverable at the specified path."

    def _inspect(self,o,data):
        kind,spec,p=o["kind"],o.get("spec",{}),o["source"]
        source=self.evidence[p]
        if kind=="clearance":
            rows=clearance.checks(source,data,spec["scope"],p)
            if any(r.get("revision")!=o["revision"] for r in rows):
                return [finding("authority","check governing revision, scope and evidence")]
            return rows
        ev={k:self.evidence[v].decode() for k,v in o.get("evidence",{}).items()}
        ev[o["locator"]]=source.decode(errors="replace")
        if kind in ("csv","json"):
            return numeric.inspect_export(kind,data,spec,ev)
        if kind in ("drawing","xlsx","memo"):
            if kind!="memo":
                require(spec["source"]==o["locator"], "source locator mismatch")
            return inspectors.inspect_export(kind,data,spec,
                           template=self.evidence.get(o.get("template")),evidence=ev)
        checks=raw_checks(kind,data,spec,ev[o["locator"]])
        if kind=="zip" and spec.get("checks") and checks[0]["status"]=="unknown":
            # This branch runs only after the byte, path and CRC checks above.
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                members={m.filename for m in z.infolist() if not m.is_dir()}
                require(members==set(spec["checks"]), "unreviewed archive member")
                inner=[]
                for path,child in spec["checks"].items():
                    require(child["kind"]!="zip" and set(child)<= {"kind","spec"},
                            "nested archives or source overrides are unsupported")
                    rows=self._inspect({**o,**child,"spec":child.get("spec",{})},z.read(path))
                    require(rows,"no member checks")
                    inner.extend(dict(row,member=path) for row in rows)
                return inner
        return checks

    async def audit(self,save=True):
        if not self.plan:
            self.rows=[finding("contract","no frozen contract")]
            self.last="No frozen contract. Deliverables unresolved."
            return self.rows
        results,files=[],{}
        for p,original in self.evidence.items():
            try:
                if await self._source(p)!=original:
                    results.append(finding(p,"source changed since registration"))
            except (OSError,ValueError,TaskError):
                results.append(finding(p,"source unavailable"))
        for o in self.plan["outputs"]:
            path=o["path"]
            try:
                data=await self.s.read_file(path)
                if not data:
                    results.append(finding(path,"empty file","fail",path=path))
                    continue
                if sum(map(len,files.values()))+len(data)>32<<20:
                    results.append(finding(path,"snapshot budget exceeded"))
                    continue
                files[path]=data
                rows=self._inspect(o,data)
                require(rows,"no checks")
                for row in rows:
                    results.append({"path":path,"source":o["locator"],"revision":o["revision"],
                                    "unit":o["unit"],"rule":o["accept"],"method":o["kind"],**row})
            except (TaskError,OSError):
                results.append(finding(path,"missing, oversized or unreadable export",path=path))
            except (LookupError,ValueError,TypeError,AttributeError,ArithmeticError,RecursionError,
                    SyntaxError,RuntimeError,zipfile.BadZipFile,NotImplementedError):
                results.append(finding(path,"invalid export or unsupported check",path=path))
        for issue in self.plan["issues"]:
            results.append(finding("open issue",issue))
        for act in self.plan["actions"]:
            results.append(finding("app action",act+" (confirm receipt separately)"))
        objective=self.plan.get("objective")
        score=Decimal(0)
        if objective:
            try:
                row,=[r for r in results if r.get("path")==objective["path"]
                      and r["item"]==objective["item"] and r["status"]=="pass"]
                score=clearance.number(row["measured"]) * (1 if objective["sense"]=="min" else -1)
            except (ValueError,LookupError,ArithmeticError):
                results.append(finding("objective","no unique verified objective measurement"))
        self.rows=results
        if clearance.accepted(results):
            self.last=f"All {len(results)} registered checks passed on reopen."
            if save and (self.best is None or score < self.best[0]):
                self.best=(score,files)
        else:
            failures=[r for r in results if r["status"]!="pass"]
            self.last=(f"{len(failures)} of {len(results)} registered checks failed or unresolved. "
                       +json.dumps(failures[:2],ensure_ascii=False)[:1200])
        self.current=files
        return results

    async def finish(self):
        await self.audit()
        if self.best is not None and self.current!=self.best[1]:
            if any(row.get("reason") in ("source unavailable","source changed since registration") for row in self.rows):
                self.last="Source changed or unavailable. Cannot authenticate a rollback."
                return
            self.last="Rollback started. Recheck pending."
            for p,b in self.best[1].items():
                await self.s.write_file(p,b)
            self.restored=True
            await self.audit(save=False)
            if self.current!=self.best[1]:
                self.last="Rollback could not be verified byte for byte."
                return
            self.last="Restored saved version. "+self.last
