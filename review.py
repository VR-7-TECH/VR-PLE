"""Evidence and snapshots exist only for this task, in memory."""
import ast
import hashlib
import shlex
import zlib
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
            if z.testzip() is not None:
                raise zipfile.BadZipFile("archive checksum error")
            missing = set(spec.get("members", []))-set(z.namelist())
            if missing:
                return [finding("archive", "missing members", "fail", required=sorted(missing))]
    elif kind == "pdf":
        require(raw.startswith(b'%PDF-') and b'%%EOF' in raw[-1024:], "PDF envelope invalid")
    return [finding(kind, "file present but substantive checks require a separate review")]



def _structure(data, names):
    """Only confirmed structural damage is grounds for replacement."""
    if not data:
        return "damaged"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if not z.infolist():
                return "damaged"
            rows = raw_checks("zip", data, {"members": names}, "")
            if any(r["status"] == "fail" for r in rows):
                return "damaged"
            if any(z.getinfo(name).file_size == 0 for name in names):
                return "damaged"
            return "intact" if set(z.namelist()) == set(names) else "extra"
    except (zipfile.BadZipFile, EOFError, zlib.error):
        return "damaged"
    except (OSError, ValueError, RuntimeError, LookupError):
        return "unknown"


# Validate an existing regular task-side target immediately before a bridge write.
# Arguments are the output path, byte length and digest, never the archive contents.
_PREFLIGHT = """import hashlib, pathlib, sys
p = pathlib.Path(sys.argv[1])
ok = (p.is_absolute() and p.resolve(strict=True) == p and p.is_file()
      and p.stat().st_nlink == 1 and p.stat().st_size == int(sys.argv[2])
      and hashlib.sha256(p.read_bytes()).hexdigest() == sys.argv[3])
sys.exit(0 if ok else 1)
"""


class Review:
    def __init__(self,session):
        self.s = session
        self.plan = None
        self.site = None
        self.evidence = {}
        self.best = None
        self.preliminary = None
        self.recovery_attempted = False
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
        if kind=="site" and self.site is not None:
            import site_review
            return site_review.inspect(data,json.loads(self.evidence[site_review.SOURCE]),self.site)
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
        if kind=="zip" and checks[0]["status"]=="unknown":
            import zip_gaps
            return zip_gaps.inspect(data)+checks
        return checks

    async def audit(self,save=True):
        if not self.plan:
            self.rows=[finding("contract","no frozen contract")]
            self.last="No frozen contract. Deliverables unresolved."
            # Offer diagnostics even when a compact solver used the shell directly.
            import re, zip_gaps
            targets=set(re.findall(r'(?<![\w./-])((?:/filesystem/[A-Za-z0-9_-][\w.-]{0,130}/)?output/[A-Za-z0-9_-][\w.-]{0,110}\.zip)\b',self.s.instruction,re.I))
            if len(targets)==1:
                try:
                    payload=await self.s.read_file(next(iter(targets)))
                    self.rows.extend(zip_gaps.inspect(payload))
                    if len(self.rows)>1:
                        self.last+=" Workbook review "+json.dumps(self.rows[1:3])[:800]
                except (TaskError, OSError, LookupError, ValueError):
                    pass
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
                    SyntaxError,RuntimeError,zipfile.BadZipFile,NotImplementedError,zlib.error,EOFError):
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

    def remember_package(self, path):
        """Keep one original, structurally intact archive outside the accepted solutions."""
        if (self.preliminary is not None or not self.plan or len(self.plan["outputs"]) != 1
                or self.evidence != {"@task": self.s.instruction.encode()}):
            return
        output = self.plan["outputs"][0]
        names = tuple(output["spec"].get("members", ()))
        data = self.current.get(path)
        if (output["kind"] == "zip" and output["path"] == path and names
                and _structure(data, names) == "intact"):
            self.preliminary = (path, names, data)

    async def _recover_package(self):
        path, names, original = self.preliminary
        if self.evidence != {"@task": self.s.instruction.encode()}:
            return
        current = self.current.get(path)
        if current is None:
            # A missing, oversized or inaccessible file is ambiguous. Only a successful
            # zero-length read is a known empty export.
            if not any(r.get("path") == path and r.get("reason") == "empty file" for r in self.rows):
                return
            current = b""
        if current == original or _structure(current, names) != "damaged":
            return
        args = ["python3", "-IB", "-c", _PREFLIGHT, path, str(len(current)),
                hashlib.sha256(current).hexdigest()]
        check = await self.s.exec(shlex.join(args), min(8, self.s.limits.get("exec_timeout_sec", 8)))
        if (check.get("exit_code") != 0 or check.get("timed_out")
                or self.evidence != {"@task": self.s.instruction.encode()}):
            return
        self.recovery_attempted = True
        self.last = "Preliminary archive recovery started. Verification pending."
        await self.s.write_file(path, original)
        await self.audit(save=False)
        if self.current.get(path) != original or self.evidence != {"@task": self.s.instruction.encode()}:
            self.last = "Preliminary archive recovery could not be verified."
            return
        self.restored = True
        self.last = "Recovered preliminary archive. Engineering checks remain unresolved. " + self.last

    async def finish(self):
        await self.audit()
        if self.best is None and self.preliminary is not None:
            await self._recover_package()
            return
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
