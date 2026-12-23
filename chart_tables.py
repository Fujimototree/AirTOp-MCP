"""Source-bound review of the 2024 ZSFZ vector charts. Not a generic OCR tool."""
from pathlib import Path
import hashlib
import re
from datetime import date

SHEETS = ("4Y01", "4Z01", "4Z02", "4Z03", "4Z04", "4Z05", "4Z06", "3C", "3D", "4C", "4D")
PROC = r"[A-Z0-9]{2,5}-[0-9]{2}[AD]"
FIX = r"[A-Z][A-Z0-9]{1,4}"


def effective_date(page_text):
    """Keep the separator before the adjacent publication date on even pages."""
    matches = re.findall(r"EFF\s*(\d{4}-\d{1,2}-\d{1,2})(?!\d)", page_text)
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous chart effective date")
    date(*map(int, matches[0].split("-")))
    return matches[0]


def coordinate(raw):
    """Handle degrees and decimal minutes as well as degrees/minutes/seconds."""
    value = raw.replace("¡ã", "°").replace("′", "'").replace("″", '"')
    axis = r"(\d{2,3})°(\d{1,2}(?:\.\d+)?)'(?:(\d{1,2}(?:\.\d+)?)" + '")?'
    match = re.fullmatch("N" + axis + "E" + axis, value)
    if not match:
        raise ValueError(f"Unknown 4Y coordinate {raw!r}")
    def angle(d, m, s, limit):
        if (s and "." in m) or float(m) >= 60 or float(s or 0) >= 60:
            raise ValueError(f"Invalid minute/second in {raw}")
        v = int(d) + float(m) / 60 + float(s or 0) / 3600
        if v > limit:
            raise ValueError(f"Out-of-range coordinate {raw}")
        return v
    g = match.groups()
    return dict(lat=angle(*g[:3], 90), lon=angle(*g[3:], 180))


def read_fixes(words):
    out = {}
    for x, y, _, _, raw, *_ in words:
        if not re.match(r"N\d\d\D", raw) or "E" not in raw:
            continue
        ids = [w[4] for w in words if 0 < x-w[0] < 35 and abs(y-w[1]) < 1.5 and re.fullmatch(FIX, w[4])]
        if len(ids) != 1 or ids[0] in out:
            raise ValueError(f"4Y01 ambiguous row at {x},{y}")
        out[ids[0]] = dict(location=coordinate(raw), raw=raw, row_y_pt=round(y, 2))
    return out


def summaries(words):
    pairs = {}
    for x, y, _, _, route, *_ in words:
        if not re.fullmatch(FIX + "(?:-" + FIX + "){2,}", route):
            continue
        ids = [w[4] for w in words if 0 < x-w[0] < 85 and abs(w[1]-y) < 5 and re.fullmatch(PROC, w[4])]
        if len(ids) != 1 or ids[0] in pairs:
            raise ValueError(f"Ambiguous route summary {route}")
        pairs[ids[0]] = route.split("-")
    return pairs


def coding(page, sheet, groups, carry):
    if abs(page.rect.width-419.528) > 1 or page.rotation or "数据库编码" not in page.get_text():
        raise ValueError(f"{sheet} is not the supported 4Z table layout")
    ws = page.get_text("words")
    # Short horizontal strokes in the altitude column, not the full-width grid.
    bars = [d["rect"] for d in page.get_drawings() if 218 < d["rect"].x0
            and d["rect"].x1 < 261 and d["rect"].height < .2 and d["rect"].width > 7]
    rows = sorted([w for w in ws if re.fullmatch(r"RWY\d\d(?:/\d\d)?", w[4])
                   or (30 < w[0] < 50 and 76 < w[1] < 560 and re.fullmatch("[A-Z]{2}", w[4]))], key=lambda w:w[1])
    current = carry
    for item in rows:
        y, code = item[1], item[4]
        line = sorted((w for w in ws if abs(w[1]-y) < 1.6), key=lambda w:w[0])
        if code.startswith("RWY"):
            title = "".join(w[4] for w in line if w[0] >= item[0])
            name = re.search(PROC, title)
            current = dict(title=title, runway=code[3:], name=name[0] if name else title,
                           by_atc="byATC" in title, rows=[])
            groups.append(current)
            continue
        if not current or code not in {"IF","TF","CF","DF","HM","CA"}:
            raise ValueError(f"Unrecognized or orphaned row {sheet} {code} {y}")
        def cell(a, b, pattern):
            vals = [w[4] for w in line if a <= w[0] < b and re.fullmatch(pattern,w[4])]
            if len(vals) > 1:
                raise ValueError(f"Ambiguous column at {sheet} {y}")
            return vals[0] if vals else None
        fix = cell(51, 93, FIX)
        if (fix is None) != (code == "CA"):
            raise ValueError(f"Missing or unexpected fix {sheet} {y}")
        # A double-height cell is centred between two text lines, e.g. 'or by ATC'.
        alt_text = sorted([w for w in ws if 220 <= w[0] < 263 and abs(w[1]-y) < 6.7],
                          key=lambda w:(round(w[1],1), w[0]))
        alt = [w for w in alt_text if w[4].isdigit()]
        bounds = {"min_m":None,"max_m":None,"plain_m":None}
        for w in alt:
            high = any(abs(r.y0-w[1]) < 1.25 and r.x0 <= w[0]+2 for r in bars)
            low = any(abs(r.y0-w[3]) < 1.25 and r.x0 <= w[0]+2 for r in bars)
            for k, flag in (("min_m",low),("max_m",high),("plain_m",not low and not high)):
                if flag:
                    if bounds[k] is not None:
                        raise ValueError(f"Conflicting {k} {sheet} {fix}")
                    bounds[k] = int(w[4])
        speed = cell(264,305,r"MAX\d+")
        row = dict(sheet=sheet, bbox_pt=[29,round(y-3,2),391,round(y+9,2)], path=code, fix=fix,
                   fly_over=cell(94,136,"Y") == "Y", mag=cell(136,179,r"\d{3}"),
                   turn=cell(179,221,"[RL]"), max_kt=int(speed[3:]) if speed else None,
                   atc_alt=any(w[4]=="ATC" for w in alt_text), nav=cell(349,392,r"RN(?:AV|P)[\d.]+"),
                   vpa_tch=cell(306,349,r"-3.*"), **bounds)
        if not row["nav"]:
            raise ValueError(f"Check nav field {sheet} {y}")
        current["rows"].append(row)
    return current if "本程序未完" in page.get_text() else None


def review(bridge, project_id, source_ids):
    """Only read the project's frozen PDFs, never take filesystem paths from a caller."""
    import pymupdf
    root = bridge.project_dir(project_id) / "procedure_sources"
    if set(source_ids) != set(SHEETS):
        raise ValueError("Required sheets: " + ", ".join(SHEETS))
    groups, routes, dates, carry = [], {}, {}, None
    for sheet in SHEETS:
        digest = source_ids[sheet]
        if not re.fullmatch("[0-9a-f]{64}",digest):
            raise ValueError("Use a prepared source_id")
        file = root / digest / "source.pdf"
        if not file.resolve().is_relative_to(root.resolve()):
            raise ValueError("Source outside project")
        raw = file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Prepared source changed")
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            page = doc[0]
            raw_text = page.get_text()
            text = re.sub(r"\s", "", raw_text)
            if len(doc) != 1 or ("ZSFZ-"+sheet) not in text:
                raise ValueError(f"Wrong chart: {sheet}")
            dates[sheet] = effective_date(raw_text)
            if sheet == "4Y01":
                fixes = read_fixes(page.get_text("words"))
            elif sheet.startswith("4Z"):
                carry = coding(page,sheet,groups,carry)
            else:
                for name, sequence in summaries(page.get_text("words")).items():
                    if name in routes:
                        raise ValueError("Repeated route in chart summaries")
                    routes[name] = dict(sheet=sheet, fixes=sequence)
    if carry or len(fixes) != 48 or len(routes) != 26 or any(not g["rows"] for g in groups):
        raise ValueError(f"Incomplete ZSFZ set: {len(fixes)} fixes, {len(routes)} summaries, continuation={bool(carry)}")
    checked = set()
    for group in groups:
        name = group["name"]
        seq = [r["fix"] for r in group["rows"] if r["fix"] is not None]
        if set(seq)-set(fixes):
            raise ValueError(f"Missing coordinates for {name}")
        if re.fullmatch(PROC, name):
            if name in checked or routes.get(name,{}).get("fixes") != seq:
                raise ValueError(f"4Z vs summary mismatch: {name} {seq} / {routes.get(name)}")
            checked.add(name)
    if checked != set(routes):
        raise ValueError("Unmatched chart summaries")
    return dict(airport="ZSFZ", source_ids=source_ids, effective=dates, fixes=fixes, groups=groups,
                summaries=routes, matched=len(checked), project_modified=False,
                scope="2024 ZSFZ vector layout only. Check bars, conditions, approach profiles and footnotes visually before modeling.")
