"""Static rendering of validated StemPack Check comparisons."""
from html import escape


STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f4f5f1;color:#152c31;font:15px/1.45 system-ui,sans-serif}
main{max-width:1024px;margin:auto;padding:36px 32px}
header,section,h2{display:flex;align-items:center;justify-content:space-between;gap:12px}
header{padding-bottom:19px;border-bottom:1px solid #bfcac7}
strong,small,th{font:bold 12px/1.5 ui-monospace,monospace;letter-spacing:.08em;text-transform:uppercase}
strong{display:flex;align-items:center;gap:10px}
svg{width:32px;height:32px}
h1{font-size:clamp(30px,5vw,48px);letter-spacing:-.045em;line-height:1.1;margin:24px 0 10px}
p{margin:0;color:#496066}
section{display:grid;grid-template-columns:repeat(4,1fr);margin:24px 0}
.new{--ink:#a33222;--tint:#ffede6}
.persistent{--ink:#84500a;--tint:#fff1cd}
.resolved{--ink:#056953;--tint:#dcf6eb}
.unverified{--ink:#554499;--tint:#eeeafd}
section div{border-top:3px solid var(--ink);background:white;padding:12px 16px;color:var(--ink)}
b{display:block;font-size:30px;line-height:1.2;font-variant-numeric:tabular-nums}
article{background:white;border:1px solid #d5ded9;margin:16px 0;break-inside:avoid}
h2{font-size:18px;margin:0;padding:14px 18px;background:#19373c;color:white}
bdi{overflow-wrap:anywhere;white-space:pre-wrap}
h2 small{flex-shrink:0;color:#c6e3dc}
table{width:100%;border-collapse:collapse;table-layout:fixed}
td,th{padding:9px 18px;text-align:left;overflow-wrap:anywhere}
th{color:#536a6c;background:#edf1ec}
td{border-top:1px solid #e5ebe7;font-variant-numeric:tabular-nums}
td:first-child{font-weight:600}
span{display:inline-block;font-size:13px;font-weight:650;color:var(--ink);background:var(--tint);padding:3px 9px;border-radius:5px}
footer{border-top:1px solid #bfcac7;margin-top:24px;padding-top:12px;font-size:13px}
@media(max-width:680px){
 main{padding:20px 12px}section{grid-template-columns:1fr 1fr;gap:8px}
 td,th{padding:8px 5px;font-size:12px}span{padding:2px;font-size:11px}
 h2{font-size:16px;padding:12px}header small{font-size:10px;text-align:right}
}
@media print{body{background:white;font-size:11px}main{padding:0}h2,h2 small{color:#152c31;background:white}
 h1{font-size:28px}section,article{margin:10px 0}td,th{padding:5px 8px}}
"""


def delta(value):
    if value is None:
        return "Unknown"
    sign = "+" if value != "0" and not value.startswith("-") else ""
    return f"{sign}{escape(value)} ms"


def measurements(row):
    if row["sample_rate"] is None:
        return ["Unavailable"] * 4
    return [f'{row["sample_rate"]:,} Hz', str(row["channels"]),
            delta(row["duration_delta_ms"]), delta(row["start_delta_ms"])]


def render(spec, strict, old, current, changes):
    """Use only verified measurements, portable names and known check labels."""
    groups = ("new", "persistent", "resolved", "unverified")
    statuses = {(item["path"], item["check"]): group
                for group in groups for item in changes[group]}
    tiles = "".join(f'<div class="{g}"><b>{len(changes[g])}</b><small>{g.title()}</small></div>'
                    for g in groups)
    policy = "required" if strict else "optional"
    page = [f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Handoff comparison | StemPack Check</title><style>{STYLE}</style></head>
<body><main><header><strong>
<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" fill="#19373c" rx="7"/>
<path d="M7 10h12M7 16h18M13 22h12" fill="none" stroke="#87edc4" stroke-width="3"/></svg>
StemPack Check</strong><small>Delivery review / {len(current)} files</small></header>
<h1>Handoff comparison</h1>
<p>Target &nbsp; {spec['sample_rate']:,} Hz &nbsp; / &nbsp; {spec['duration_frames']:,} frames
&nbsp; / &nbsp; BWF start {spec['start_samples']:,} samples &nbsp; / &nbsp; Start {policy}</p>
<section aria-label="Check counts">{tiles}</section>
<p>Offsets are relative to the target. Positive means longer or later. Unknown means no verified timestamp.</p>"""]
    labels = [("sample_rate", "Sample rate"), ("channels", "Channels"),
              ("duration_frames", "Duration offset"), ("start_samples", "BWF start offset")]
    access = {"path": "Invalid path", "missing_file": "Missing", "unreadable": "Unreadable"}
    for path in sorted(current):
        before, after = old[path], current[path]
        target = spec.get("channels", {}).get(path)
        hint = f"Target ch. {target}" if target else ""
        page.append(f'<article><h2><bdi>{escape(path)}</bdi><small>{hint}</small></h2>'
                    '<table><thead><tr><th>Check</th><th>Before</th><th>After</th>'
                    '<th>Result</th></tr></thead><tbody>')

        def line(key, title, first, second):
            group = statuses.get((path, key))
            badge = f'<span class="{group}">{group.title()}</span>' if group else "—"
            if key == "channels" and target is None:
                badge = "No target"
            page.append(f"<tr><td>{title}</td><td>{first}</td><td>{second}</td><td>{badge}</td></tr>")

        for key, label in access.items():
            if (path, key) in statuses:
                values = [label if key in r["failed_checks"] else
                          ("Readable" if r["sample_rate"] is not None else "Unavailable")
                          for r in (before, after)]
                line(key, "File access", *values)
        for (key, label), first, second in zip(labels, measurements(before), measurements(after)):
            line(key, label, first, second)
        if (path, "start_unavailable") in statuses:
            values = ["Present" if r["start_samples"] is not None else "Unavailable"
                      for r in (before, after)]
            line("start_unavailable", "Start metadata", *values)
        page.append("</tbody></table></article>")
    page.append("""<footer><p>Counts refer to individual checks. Unverified means the newer receipt
lacks evidence. A dash means no tracked issue for that row. BWF timing uses header metadata only.</p>
</footer></main></body></html>""")
    return "\n".join(page) + "\n"
