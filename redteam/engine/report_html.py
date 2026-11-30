"""Render the red-team findings as a self-contained dark HTML console."""
from __future__ import annotations
import html

SEV = ["critical", "high", "medium", "low", "info", "pass"]
COLOR = {"critical": "#ff4d4d", "high": "#ff8a3d", "medium": "#ffd23d",
         "low": "#5db7ff", "info": "#8a93a6", "pass": "#32d583"}


def _e(s):
    return html.escape(str(s or ""))


def render(data: dict) -> str:
    score = data["score"]; grade = data["grade"]; counts = data["counts"]
    findings = data["findings"]
    arc = min(360, int(360 * score / 100))
    ring = COLOR["pass"] if score >= 80 else COLOR["medium"] if score >= 55 else COLOR["critical"]

    chips = "".join(
        f'<span class="chip" style="--c:{COLOR[s]}">{s} <b>{counts.get(s,0)}</b></span>'
        for s in SEV)

    rows = []
    for s in SEV:
        group = [f for f in findings if f["severity"] == s]
        if not group:
            continue
        rows.append(f'<h2 class="sev" style="--c:{COLOR[s]}">{s.upper()} '
                    f'<span class="n">{len(group)}</span></h2>')
        for f in group:
            ev = f'<pre class="ev">{_e(f["evidence"])}</pre>' if f.get("evidence") else ""
            meta = " · ".join(x for x in (f.get("cwe"), f.get("owasp")) if x)
            rem = f'<div class="rem"><b>Fix</b> {_e(f["remediation"])}</div>' if f.get("remediation") else ""
            rows.append(f"""
      <div class="card" style="--c:{COLOR[s]}">
        <div class="ct"><span class="dot"></span><span class="tt">{_e(f["title"])}</span>
          <span class="probe">{_e(f["probe"])}/{_e(f["ident"])}</span></div>
        <div class="dt">{_e(f["detail"])}</div>
        {ev}{rem}
        <div class="tax">{_e(meta)}</div>
      </div>""")

    body = "\n".join(rows)
    agg = "aggressive" if data.get("meta", {}).get("aggressive") else "safe"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NESS Red Team — {_e(data['target'])}</title>
<style>
:root{{--bg:#0b0e14;--pan:#121722;--ln:#1e2636;--tx:#e6ebf2;--mut:#8a93a6}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--tx);font:14px/1.5 -apple-system,Segoe UI,Inter,system-ui,sans-serif}}
.wrap{{max-width:1040px;margin:0 auto;padding:28px 20px 80px}}
header{{display:flex;gap:26px;align-items:center;flex-wrap:wrap;border-bottom:1px solid var(--ln);padding-bottom:22px}}
.gauge{{width:128px;height:128px;border-radius:50%;flex:0 0 auto;
  background:conic-gradient({ring} {arc}deg,#222a3a {arc}deg);display:grid;place-items:center}}
.gauge .inner{{width:100px;height:100px;border-radius:50%;background:var(--pan);display:grid;place-items:center;text-align:center}}
.gauge .g{{font-size:30px;font-weight:800;line-height:1}}
.gauge .s{{font-size:11px;color:var(--mut)}}
h1{{margin:0 0 4px;font-size:20px;letter-spacing:.3px}}
.sub{{color:var(--mut);font-size:12.5px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.chips{{margin-top:12px;display:flex;gap:8px;flex-wrap:wrap}}
.chip{{border:1px solid var(--ln);border-left:3px solid var(--c);background:var(--pan);
  padding:4px 10px;border-radius:7px;font-size:12px;color:var(--mut);text-transform:capitalize}}
.chip b{{color:var(--c);font-size:13px}}
h2.sev{{margin:30px 0 10px;font-size:13px;letter-spacing:1.4px;color:var(--c);
  border-left:3px solid var(--c);padding-left:10px}}
h2.sev .n{{color:var(--mut);font-weight:400}}
.card{{background:var(--pan);border:1px solid var(--ln);border-left:3px solid var(--c);
  border-radius:9px;padding:13px 15px;margin:9px 0}}
.ct{{display:flex;align-items:center;gap:9px;flex-wrap:wrap}}
.dot{{width:8px;height:8px;border-radius:50%;background:var(--c);box-shadow:0 0 8px var(--c)}}
.tt{{font-weight:650}}
.probe{{margin-left:auto;font-family:ui-monospace,monospace;font-size:11px;color:var(--mut)}}
.dt{{color:#c3cad6;margin:7px 0 0;font-size:13px}}
.rem{{margin-top:8px;font-size:12.5px;color:#aeb8c8}}
.rem b{{color:var(--c)}}
.ev{{background:#0a0d13;border:1px solid var(--ln);border-radius:6px;padding:8px 10px;
  margin:8px 0 0;overflow:auto;font-size:11.5px;color:#9fb0c8;white-space:pre-wrap;max-height:160px}}
.tax{{margin-top:7px;font-size:11px;color:var(--mut);font-family:ui-monospace,monospace}}
footer{{margin-top:40px;color:var(--mut);font-size:11.5px;text-align:center}}
</style></head><body><div class="wrap">
<header>
  <div class="gauge"><div class="inner"><div><div class="g" style="color:{ring}">{grade}</div>
   <div class="s">/ 10</div></div></div></div>
  <div>
    <h1>NESS Suite · Red Team Report</h1>
    <div class="sub">target {_e(data['target'])} · {_e(data['generated'])} · {len(findings)} findings · {_e(data['duration_sec'])}s · {agg} mode · score {score}/100</div>
    <div class="chips">{chips}</div>
  </div>
</header>
{body}
<footer>NESS RED TEAM — self-pentest console · real HTTP against a live target, no mocks · PrivateNess Network</footer>
</div></body></html>"""
