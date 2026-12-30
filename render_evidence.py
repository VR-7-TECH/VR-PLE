"""Build new reports from structured evidence. No source documents are embedded."""
from __future__ import annotations

import math
import re
from html import escape
from pathlib import Path


def _text(value):
    if isinstance(value, (list, tuple)):
        return ", ".join(filter(None, map(_text, value)))
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    if not isinstance(value, (str, int, float)):
        return ""
    s = str(value).encode("utf-8", "replace").decode()
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f\ufffe\uffff]", " ", s).strip()


def _num(x):
    if isinstance(x, (str, int, float)) and not isinstance(x, bool):
        try:
            n = float(x)
            if math.isfinite(n) and abs(n) <= 1e12:
                return n
        except (ValueError, OverflowError):
            pass
    return None


PANEL = "tag line orientation width_ft height_ft thickness_in top_z_ft x_ft y_ft x2_ft y2_ft s0_ft s1_ft".split()
PEAK = "patch cp azimuth_deg".split()
REGISTER = "document clause requirement value units items".split()


def _rows(data):
    groups = []
    for key, fields in (("panels", PANEL), ("peaks", PEAK), ("register", REGISTER)):
        rows = []
        for item in data.get(key) or []:
            if not isinstance(item, dict):
                continue
            row = {}
            for k in fields:
                v = item.get(k)
                if k.endswith(("_ft", "_in", "_deg")) or k == "cp":
                    v = _num(v)
                    if k in ("width_ft", "height_ft", "thickness_in") and v is not None and v <= 0:
                        v = None
                elif k not in ("value", "orientation") or type(v) not in (int, float) or _num(v) is None:
                    v = _text(v)
                if v is not None and v != "":
                    row[k] = v
            if key == "panels":
                if all(k in row for k in ("x_ft", "y_ft", "x2_ft", "y2_ft")):
                    d = math.hypot(row["x2_ft"] - row["x_ft"], row["y2_ft"] - row["y_ft"])
                    if d > 0:
                        row["span_ft"] = d
                        if "width_ft" in row:
                            row["difference_ft"] = abs(d - row["width_ft"])
                if "height_ft" in row and "width_ft" in row:
                    row["gross_area_ft2"] = row["width_ft"] * row["height_ft"]
            if row:
                rows.append(row)
        groups.append(rows)
    return groups


def _fmt(v):
    return f"{v:.8g}" if type(v) is float else _text(v)


def _report(data, groups):
    """Yield headings, text and compact tables from the same values for both formats."""
    panels, peaks, register = groups
    notes = [_text(v) for v in data.get("notes") or [] if isinstance(v, str) and _text(v)]
    if notes:
        yield "h", "Evidence and source notes"
        for note in notes:
            yield "p", note
    if data.get("basis"):
        yield "h", "Applied wind basis"
        yield "t", (data["basis"], [("item","item",1.8),("value","value",1.3),("source","source",3)])
    if data.get("loads"):
        yield "h", "ASD line loads at the deck"
        yield "p", "These applied loads do not give the resisting reactions. The pressure cases below use a common inward-positive sign convention."
        yield "t", (data["loads"], [("scenario","Case",1),("line","Line",1),("line_load_plf","Applied load (plf)",1.8)])
    if data.get("resultants"):
        yield "h", "Applied plan resultants about model origin"
        yield "p", "Positive inward line loads. Counterclockwise torque is positive. Support reactions are separate."
        yield "t", (data["resultants"], [("scenario","Case",1), ("fx_kip","Fx (kip)",1),
                    ("fy_kip","Fy (kip)",1), ("mz_kip_ft","Mz (kip-ft)",1.2), ("residual","Residual",1.2)])
    if panels:
        yield "h", "Panel geometry"
        areas = [p["gross_area_ft2"] for p in panels if "gross_area_ft2" in p]
        checks = [p["difference_ft"] for p in panels if "difference_ft" in p]
        located = sum("span_ft" in p for p in panels)
        yield "p", f"Distinct plan endpoints are resolved for {located} of {len(panels)} panel records."
        if areas:
            yield "p", (f"Gross rectangular area = width x height. Sum over {len(areas)} of {len(panels)} panels = "
                        f"{_fmt(math.fsum(areas))} ft². This projection takes no deductions for openings or cuts.")
        if checks:
            yield "p", (f"Plan span = sqrt((x2 - x1)² + (y2 - y1)²). The largest absolute difference "
                        f"between span and width ({len(checks)} compared) is {_fmt(max(checks))} ft. "
                        "The two dimensions may use different reference points.")
        yield "t", (panels, [
            ("tag","Panel",1.6), ("line","Line",1), ("width_ft","Width (ft)",1),
            ("height_ft","Height (ft)",1), ("thickness_in","Thick. (in)",1),
            ("top_z_ft","Top Z (ft)",1), ("span_ft","Span (ft)",1),
            ("difference_ft","Abs. diff. (ft)",1), ("gross_area_ft2","Gross (ft²)",1.1)])
        if any(any(k in r for k in PANEL[7:] + ["orientation"]) for r in panels):
            yield "t", (panels, [
                ("tag","Panel",1.6), ("orientation","Orientation",1.5), ("s0_ft","S0 (ft)",1),
                ("s1_ft","S1 (ft)",1), ("x_ft","X1 (ft)",1), ("y_ft","Y1 (ft)",1),
                ("x2_ft","X2 (ft)",1), ("y2_ft","Y2 (ft)",1)])
    if peaks:
        yield "h", "Reported pressure coefficients"
        cp = [r["cp"] for r in peaks if "cp" in r]
        if cp:
            yield "p", (f"Of the supplied peak values (n = {len(cp)}), the minimum is {_fmt(min(cp))} "
                        f"(n = {cp.count(min(cp))}) and the maximum is {_fmt(max(cp))} "
                        f"(n = {cp.count(max(cp))}). All reported ties are retained.")
        # Summarize rather than republish rows of the input coefficient table.
        groups = {}
        for row in peaks:
            if 'azimuth_deg' in row and 'cp' in row:
                groups.setdefault(row['azimuth_deg'], []).append(row['cp'])
        if groups:
            summary=[dict(heading=k,n=len(v),average=math.fsum(v)/len(v),rms=math.sqrt(math.fsum(x*x for x in v)/len(v))) for k,v in sorted(groups.items())]
            yield "p", "Directional counts include tied absolute peaks. Statistics use only the selected peaks. Never combine extrema across directions as one simultaneous case."
            yield "t", (summary, [("heading","Azimuth (deg)",1), ("n","Peak count",1), ("average","Mean Cp",1),("rms","RMS Cp",1)])
    if register:
        yield "h", "Requirement register"
        yield "t", (register, list(zip(REGISTER, ("Source","Clause","Requirement","Value","Units","Items"),
                                       (1.7,1,2.8,1.2,1.2,1.3))))
    analysis = _text(data.get("analysis"))
    if analysis:
        yield "h", "Model interpretation"
        yield "p", analysis
    yield "h", "Limits of the evidence"
    yield "p", ("Blank cells indicate unavailable evidence. Calculations use only the records supplied. "
                "Check source coverage, reference levels and applicable tolerances before relying on these results.")


def _table(block):
    rows, cols = block
    cols = [(key, title, w) for key, title, w in cols if any(key in row for row in rows)]
    return [w for _, _, w in cols], [[title for _, title, _ in cols]] + [
        [_fmt(row.get(k)) for k, _, _ in cols] for row in rows]


def _md(path, title, blocks):
    def plain(s):
        return re.sub(r"([\\|`*_\[\]#!~])", r"\\\1", escape(s, quote=False)).replace("\n", "<br>")
    out = ["# " + plain(title)]
    for kind, part in blocks:
        if kind == "t":
            _, rows = _table(part)
            rows.insert(1, ["---"] * len(rows[0]))
            out.append("\n".join("| " + " | ".join(map(plain, row)) + " |" for row in rows))
        else:
            out.append(("## " if kind == "h" else "") + plain(part))
    path.write_text("\n\n".join(out) + "\n", encoding="utf-8")


def _pdf(path, title, blocks):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, LongTable, TableStyle
    navy, teal = HexColor("#153753"), HexColor("#006B63")
    doc = SimpleDocTemplate(str(path), pagesize=(612,792), title=title, leftMargin=40,
                            rightMargin=40, topMargin=50, bottomMargin=52)
    def para(text, size=10, bold=False, color=navy, pad=0):
        text = escape(text, quote=False).replace("\n", "<br/>")
        return Paragraph(text, ParagraphStyle("report", fontName="Helvetica-Bold" if bold else "Helvetica",
                         textColor=color, fontSize=size, leading=size*1.33, spaceAfter=pad,
                         spaceBefore=7 if size==14 else 0, keepWithNext=bool(size==14)))
    def frame(c, d):
        c.setFillColor(teal)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(46,760,"ENGINEERING REVIEW")
        c.setStrokeColor(teal)
        c.line(46,752,566,752)
        c.drawRightString(566,29,f"Page {d.page}")
    story = [para(title,21,True,pad=6)]
    for kind, part in blocks:
        if kind == "h":
            story.append(para(part,14,True,teal,6))
        elif kind == "p":
            story.append(para(part, pad=6))
        else:
            weights, rows = _table(part)
            widths = [520*w/sum(weights) for w in weights]
            cells = [[para(text,8,i==0,HexColor("#FFFFFF") if not i else navy)
                      for text in row] for i,row in enumerate(rows)]
            story.append(LongTable(cells, colWidths=widths, repeatRows=1, splitInRow=1,
                spaceAfter=10, style=TableStyle([
                    ("BACKGROUND",(0,0),(-1,0),navy),
                    ("ROWBACKGROUNDS",(0,1),(-1,-1),[HexColor("#EEF4F5"),HexColor("#FFFFFF")]),
                    ("VALIGN",(0,0),(-1,-1),"TOP"), ("LEFTPADDING",(0,0),(-1,-1),4),
                    ("RIGHTPADDING",(0,0),(-1,-1),4)])))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)

_ALIASES = {
    "panel":"tag", "panel_id":"tag", "panel_tag":"tag", "panel_mark":"tag", "panel_name":"tag",
    "wall_line":"line", "line_id":"line", "x1_ft":"x_ft", "y1_ft":"y_ft", "t_in":"thickness_in",
    "orientation_deg":"orientation", "panel_width_ft":"width_ft", "panel_height_ft":"height_ft", "panel_thickness_in":"thickness_in",
    "top_elevation_ft":"top_z_ft", "start_station_ft":"s0_ft", "end_station_ft":"s1_ft",
    "patch_id":"patch", "azimuth_degrees":"azimuth_deg", "pressure_coefficient":"cp",
    "source":"document", "source_document":"document", "document_id":"document", "doc":"document",
    "clause_id":"clause", "section":"clause", "requirement_text":"requirement", "unit":"units",
    "source_doc":"document", "clause_reference":"clause", "applicable_items":"items", "affected_items":"items", "item_ids":"items",
}
_FIELDS = [set(PANEL + ["span_ft", "gross_area_ft2"]), set(PEAK), set(REGISTER)]


def _field(label):
    k = re.sub("[^a-z0-9]+", "_", label.lower().replace("°"," deg").replace("²","2")).strip("_")
    return _ALIASES.get(k,k)


def _xlsx(path, template, groups):
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from zipfile import ZipFile
    if template.is_symlink() or not template.is_file():
        return "skipped: no matching regular template"
    with ZipFile(template) as package:
        if sum(f.file_size for f in package.infolist()) > 64*1024*1024:
            return "skipped: template exceeds size limit"
    src = load_workbook(template, read_only=True, keep_links=False, data_only=False)
    out = Workbook()
    out.remove(out.active)
    try:
        for sheet in src.worksheets:
            ws = out.create_sheet(sheet.title)
            # A title can precede a header. Do not reuse any formulas or body cells.
            header = []
            at = 1
            for i,cells in enumerate(sheet.iter_rows(max_row=10, max_col=180),1):
                labels = [_text(c.value) if c.data_type == "s" else "" for c in cells]
                while labels and not labels[-1]:
                    labels.pop()
                if not labels:
                    continue
                if not header:
                    at,header = i,labels
                recognized = {_field(s) for s in labels} & set.union(*_FIELDS)
                if recognized or sum(bool(s) for s in labels) >= 2:
                    at,header = i,labels
                    break
            if not header:
                continue
            keys = [_field(s) for s in header]
            matches = [len(set(keys) & fields) for fields in _FIELDS]
            # A line can own many panels. Repeating a panel's line on each
            # row of an unrelated scenario schedule would imply a false join.
            if (set(keys) & _FIELDS[0]) == {"line"}:
                matches[0] = 0
            best = max(matches)
            rows = groups[matches.index(best)] if best and matches.count(best)==1 else []
            load_fields = ("scenario", "line", "line_load_plf")
            if all(keys.count(k) == 1 for k in load_fields):
                rows = []
                for item in (groups[3] or []) if len(groups) > 3 else []:
                    if not isinstance(item, dict):
                        continue
                    scenario, line = (_text(item.get(k)) for k in load_fields[:2])
                    load = _num(item.get("line_load_plf"))
                    if scenario and line and load is not None:
                        rows.append(dict(scenario=scenario, line=line, line_load_plf=load))
            ws.freeze_panes = "A"+str(at+1)
            ws.row_dimensions[at].height = 32
            for j,(name,key) in enumerate(zip(header,keys),1):
                if not name:
                    continue
                width = min(54,max(len(name)+3,14,max((len(_text(r.get(key)))+2 for r in rows),default=0)))
                ws.column_dimensions[get_column_letter(j)].width = width
                h = ws.cell(at,j,name)
                h.data_type = "s"
                h.fill = PatternFill("solid", fgColor="153753")
                h.font = Font(bold=True,color="FFFFFF")
                h.alignment = Alignment(vertical="center",wrap_text=True)
                for idx,row in enumerate(rows,at+1):
                    if key not in row:
                        continue
                    value = row[key]
                    cell = ws.cell(idx,j,value)
                    if isinstance(value,str):
                        cell.data_type = "s"  # Never interpret evidence as a formula.
                    cell.alignment = Alignment(vertical="top",wrap_text=True)
                    if (idx-at)%2:
                        cell.fill = PatternFill("solid",fgColor="EEF4F5")
            if rows:
                ws.auto_filter.ref = f"A{at}:{get_column_letter(len(header))}{at+len(rows)}"
    finally:
        src.close()
    if not out.sheetnames:
        return "skipped: template has no worksheets"
    out.save(path)
    return "written"


def _dxf(path, panels):
    located = [r for r in panels if "span_ft" in r]
    sized = [r for r in panels if "gross_area_ft2" in r]
    if not located and not sized:
        return "skipped: no resolved segments or dimension pairs"
    import ezdxf
    from ezdxf import units
    from ezdxf.enums import TextEntityAlignment
    drawing = ezdxf.new("R2010",units=units.FT)
    m = drawing.modelspace()
    for layer,color in [("PANEL",7),("LABELS",4),("DIMENSIONS",3)]:
        drawing.layers.add(layer,color=color)
    def label(x,y,s,h,angle=0):
        s = re.sub(r"[\x00-\x1f%\\]", " ",s)[:180]
        m.add_text(s,height=h,rotation=angle,dxfattribs={"layer":"LABELS"}).set_placement(
            (x,y),align=TextEntityAlignment.MIDDLE_CENTER)
    if located:
        for r in located:
            x,y,u,v = [r[k] for k in ("x_ft","y_ft","x2_ft","y2_ft")]
            m.add_line((x,y),(u,v),dxfattribs={"layer":"PANEL"})
            a = (math.atan2(v-y,u-x)+math.pi/2)%math.pi-math.pi/2
            tag = r.get("tag","")
            name = f"{tag}  {_fmt(r['span_ft'])} ft".strip()
            h = r["span_ft"]/max(30,len(name))
            label((x+u)/2-1.5*h*math.sin(a),(y+v)/2+1.5*h*math.cos(a),name,h,math.degrees(a))
        xs = [r[k] for r in located for k in ("x_ft","x2_ft")]
        ys = [r[k] for r in located for k in ("y_ft","y2_ft")]
        h = max(max(xs)-min(xs),max(ys)-min(ys))/52
        label((min(xs)+max(xs))/2,max(ys)+4*h,
              f"PLAN SEGMENTS (ft)   |   {len(located)} of {len(panels)} panels located",h)
    else:
        w = max(r["width_ft"] for r in sized)
        t = max(r["height_ft"] for r in sized)
        h = max(w,t)/38
        cols = min(5,math.ceil(math.sqrt(len(sized))))
        dx,dy = w+18*h,t+16*h
        label((dx*(cols-1)+w)/2,t+10*h,"SCHEMATIC ELEVATIONS (ft)   |   SYNTHETIC LAYOUT, NO SITE POSITIONS",h)
        for i,r in enumerate(sized):
            x,y = i%cols*dx,-(i//cols)*dy
            u,v = x+r["width_ft"],y+r["height_ft"]
            m.add_lwpolyline([(x,y),(u,y),(u,v),(x,v)],close=True,dxfattribs={"layer":"PANEL"})
            if r.get("tag"):
                label((x+u)/2,v+2.5*h,r["tag"],min(h,dx/(len(r["tag"])+1)))
            for a,b,o,angle in [((x,y),(u,y),(x,y-4*h),0), ((x,y),(x,v),(x-4*h,y),90)]:
                m.add_linear_dim(base=o,p1=a,p2=b,angle=angle,
                    override={"dimtxt":h,"dimasz":h*.65,"dimdec":5,"dimlfac":1.0},
                    dxfattribs={"layer":"DIMENSIONS"}).render()
    from ezdxf import zoom
    zoom.extents(m,factor=1.15)
    drawing.saveas(path)
    return "written"


def render(dst: Path, templates: Path, requested: list[str], data: dict):
    """Write a new set of simple filenames. Return per-file status, without source text."""
    dst, templates = Path(dst), Path(templates)
    if any(not isinstance(s,str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]{0,150}\.(pdf|md|xlsx|dxf)",s,re.I)
           or ".." in s for s in requested):
        raise ValueError("Expected simple report filenames")
    if len({s.lower() for s in requested}) != len(requested):
        raise ValueError("Duplicate output name")
    if dst.is_symlink() or templates.is_symlink() or (dst.exists() and (not dst.is_dir() or any(dst.iterdir()))):
        raise ValueError("Use a fresh empty output directory and a regular template directory")
    dst.mkdir(mode=0o700,exist_ok=True)
    groups = _rows(data)
    blocks = list(_report(data,groups))
    result = {}
    for name in requested:
        path = dst/name
        title = re.sub(r"[_-]+"," ",path.stem).strip().title() or "Engineering review"
        ext = path.suffix.lower()
        try:
            if ext == ".xlsx":
                result[name] = _xlsx(path,templates/(path.stem+"_template.xlsx"),groups+[data.get("loads",[])])
            elif ext == ".dxf":
                result[name] = _dxf(path,groups[0])
            elif len(blocks)==2:
                result[name] = "skipped: no report evidence"
            else:
                (_pdf if ext==".pdf" else _md)(path,title,blocks)
                result[name] = "written"
        except Exception as exc:
            path.unlink(missing_ok=True)
            result[name] = "failed: "+type(exc).__name__
    return result
