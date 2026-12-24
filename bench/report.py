"""Turn a validation report into a self-contained HTML page with SVG charts.

No plotting dependency on purpose: the output has to survive being emailed,
committed, or opened on a machine that has never heard of matplotlib.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

W, H = 720, 300
PAD_L, PAD_R, PAD_T, PAD_B = 64, 24, 24, 46


def line_chart(series: dict[str, list[float]], labels: list[str], ylab: str) -> str:
    """series: name -> y values, one per pass."""
    colors = {"memory": "var(--mem)", "control": "var(--ctl)"}
    vals = [v for ys in series.values() for v in ys if v is not None]
    if not vals:
        return "<p>no data</p>"
    ymax = max(vals) * 1.18 or 1.0
    ymin = 0.0
    n = max(len(labels), 2)

    def x(i: int) -> float:
        return PAD_L + i * (W - PAD_L - PAD_R) / (n - 1)

    def y(v: float) -> float:
        return H - PAD_B - (v - ymin) / (ymax - ymin) * (H - PAD_T - PAD_B)

    parts = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{ylab} by pass">']

    # gridlines
    for k in range(5):
        v = ymin + (ymax - ymin) * k / 4
        yy = y(v)
        parts.append(
            f'<line x1="{PAD_L}" y1="{yy:.1f}" x2="{W-PAD_R}" y2="{yy:.1f}" '
            f'class="grid"/>'
            f'<text x="{PAD_L-8}" y="{yy+4:.1f}" class="tick" text-anchor="end">'
            f'{v:.2f}</text>'
        )
    for i, lab in enumerate(labels):
        parts.append(
            f'<text x="{x(i):.1f}" y="{H-PAD_B+22}" class="tick" '
            f'text-anchor="middle">{lab}</text>'
        )

    for name, ys in series.items():
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(ys) if v is not None)
        parts.append(
            f'<polyline points="{pts}" fill="none" stroke="{colors.get(name, "#888")}" '
            f'stroke-width="2.5" stroke-linejoin="round"/>'
        )
        for i, v in enumerate(ys):
            if v is None:
                continue
            parts.append(
                f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="4" '
                f'fill="{colors.get(name, "#888")}"/>'
            )
    parts.append(
        f'<text x="14" y="{PAD_T+4}" class="axis">{ylab}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def summarise(rows: list[dict]) -> dict:
    """Recomputed from the raw rows so wall-clock is included.

    Rung units answer "what tier did we pay for". They do not answer "how long
    did we waste", and on a domain that genuinely needs a browser the browser
    is unavoidable -- memory can only save the failed cheap attempts in front
    of it. Seconds are where that saving actually shows up.
    """
    n = len(rows)
    if not n:
        return {}
    ok = [r for r in rows if r["ok"]]
    cost = sum(r["cost"] for r in rows)
    secs = sum(r.get("seconds", 0.0) for r in rows)
    return {
        "urls": n,
        "ok": len(ok),
        "success_rate": round(len(ok) / n, 4),
        "cost_per_url": round(cost / n, 4),
        "attempts_per_url": round(sum(r["attempts"] for r in rows) / n, 4),
        "seconds_per_url": round(secs / n, 3),
        "climb_rate": round(sum(1 for r in rows if r["climbed"]) / n, 4),
        # Failure memory's own metric: the bill for pages we never got.
        "failure_cost_per_url": round(
            sum(r["cost"] for r in rows if not r["ok"]) / n, 4),
        "failure_cost_share": round(
            sum(r["cost"] for r in rows if not r["ok"]) / cost, 4) if cost else 0.0,
        "capped_rate": round(sum(1 for r in rows if r.get("capped")) / n, 4),
    }


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def group(rows: list[dict], tier: str | None = None) -> dict[tuple[int, str], dict]:
    buckets: dict[tuple[int, str], list[dict]] = {}
    for r in rows:
        if tier and r["tier"] != tier:
            continue
        buckets.setdefault((r["pass"], r["arm"]), []).append(r)
    return {k: summarise(v) for k, v in buckets.items()}


def series(stats: dict, arm: str, key: str, passes: list[int]) -> list[float | None]:
    return [stats.get((p, arm), {}).get(key) for p in passes]


def actionable_domains(rows: list[dict]) -> set[str]:
    """Domains where memory has something to say.

    Memory can change behaviour in exactly two ways: it starts above rung 1 on
    a domain whose remembered rung is higher, or it refuses to climb on a
    domain it has capped. Everywhere else the ladder behaves identically to the
    stateless control, so those domains are provably inert -- a natural placebo
    group, and the check that caught the false positive in the rung run.
    """
    started_high = {
        r["domain"] for r in rows
        if r["arm"] == "memory" and r["ok"] and r["rung"] in ("impersonate", "chrome")
    }
    capped = {
        r["domain"] for r in rows if r["arm"] == "memory" and r.get("capped")
    }
    return started_high | capped


def placebo_check(rows: list[dict], passes: list[int], key: str) -> dict:
    """Difference-in-differences against the domains memory cannot affect.

    If the placebo group improves as much as the treated group, the movement
    is the network warming up, not the library working. This is the check
    that stops a good-looking curve from being believed.
    """
    act = actionable_domains(rows)
    treated = [r for r in rows if r["domain"] in act]
    placebo = [r for r in rows if r["domain"] not in act]

    def net(subset: list[dict]) -> tuple[float, float, float, int]:
        st = {}
        for r in subset:
            st.setdefault((r["pass"], r["arm"]), []).append(r)
        s = {k: summarise(v) for k, v in st.items()}
        m = pct_drop(series(s, "memory", key, passes))
        c = pct_drop(series(s, "control", key, passes))
        n = len({r["url"] for r in subset if r["arm"] == "memory"})
        return m, c, m - c, n

    tm, tc, tnet, tn = net(treated)
    pm, pc, pnet, pn = net(placebo)
    total = tn + pn
    return {
        "treated": {"memory": tm, "control": tc, "net": tnet, "n": tn},
        "placebo": {"memory": pm, "control": pc, "net": pnet, "n": pn},
        "did": tnet - pnet,
        "corpus_effect": (tnet - pnet) * tn / total if total else 0.0,
        "share": tn / total if total else 0.0,
    }


def pct_drop(vals: list[float | None]) -> float:
    vals = [v for v in vals if v is not None]
    if len(vals) < 2 or not vals[0]:
        return 0.0
    return (vals[0] - vals[-1]) / vals[0] * 100


def judge(stats: dict, passes: list[int], key: str, label: str) -> tuple[str, str, float]:
    """Compare memory against the stateless control on one metric."""
    m = pct_drop(series(stats, "memory", key, passes))
    c = pct_drop(series(stats, "control", key, passes))
    delta = m - c
    if len(passes) < 2:
        return "INCONCLUSIVE", "Need at least two passes to see a trend.", 0.0

    # Memory has to improve on its own terms first. A large gap produced by the
    # control degrading is network noise wearing the thesis as a costume, and
    # crediting it would be the exact rescue narrative this run exists to avoid.
    MOVED, MARGIN = 8.0, 5.0

    if m < MOVED:
        if delta >= MARGIN:
            return ("CONTROL DRIFT",
                    f"Memory {label} moved only {m:+.1f}%. The {delta:.1f}-point "
                    f"gap comes from the control degrading ({c:+.1f}%), not from "
                    f"memory improving. Not evidence.", delta)
        return ("NOT SUPPORTED",
                f"Memory {label} moved {m:+.1f}% across {len(passes)} passes. "
                f"That is flat.", delta)
    if delta < MARGIN:
        return ("CONFOUNDED",
                f"Memory {label} fell {m:.1f}%, but the stateless control fell "
                f"{c:.1f}% too, so the drop is not attributable to memory.",
                delta)
    return ("SUPPORTED",
            f"Memory {label} fell {m:.1f}% while the stateless control moved "
            f"{c:+.1f}%. Net effect attributable to memory: {delta:.1f} "
            f"percentage points.", delta)


def win_guard(stats: dict, passes: list[int]) -> tuple[bool, str]:
    """Did the cap buy its saving by giving up on pages that were winnable?

    This is the kill condition, fixed before the data landed: a cap that drops
    the success rate is not saving money, it is declining to do the work. It
    has to be checked against the stateless control on the same pass, because
    sites go down on their own.
    """
    last = passes[-1]
    mem = stats.get((last, "memory"), {}).get("success_rate")
    ctl = stats.get((last, "control"), {}).get("success_rate")
    first = stats.get((passes[0], "memory"), {}).get("success_rate")
    if mem is None or ctl is None or first is None:
        return True, "No success-rate data to check."
    TOL = 0.02  # 2 points; below that is one or two flaky sites, not the cap
    lost_vs_control = ctl - mem
    lost_vs_start = first - mem
    if lost_vs_control > TOL or lost_vs_start > TOL:
        return False, (
            f"Success rate fell to {mem:.1%} against {ctl:.1%} for the "
            f"stateless control on the same pass (and {first:.1%} for memory "
            f"on pass 1). The cap is not saving cost, it is skipping pages "
            f"that were still winnable."
        )
    return True, (
        f"Success rate held at {mem:.1%}, against {ctl:.1%} for the stateless "
        f"control on the same pass. The saving did not come out of wins."
    )


def cap_verdict(overall: dict, passes: list[int], pc: dict) -> tuple[str, str]:
    """The headline, judged against thresholds set before the run.

    Order matters: the kill condition is checked first, so a saving bought by
    abandoning winnable pages can never be reported as a success.
    """
    kept_wins, wins_text = win_guard(overall, passes)
    m = pct_drop(series(overall, "memory", "cost_per_url", passes))
    c = pct_drop(series(overall, "control", "cost_per_url", passes))
    fail = pct_drop(series(overall, "memory", "failure_cost_per_url", passes))
    TARGET = 20.0  # stated before the data: below this, failure memory is dead

    if not kept_wins:
        return "FAKE SAVING", (
            f"Cost per URL fell {m:.1f}%, and it does not count. {wins_text} "
            f"The rung thesis died of a flat curve; this one dies of a stolen "
            f"one."
        )
    if m < TARGET:
        return "NOT SUPPORTED", (
            f"Cost per URL moved {m:+.1f}% across {len(passes)} passes against "
            f"a {TARGET:.0f}% bar set before the run, while the stateless "
            f"control moved {c:+.1f}%. Failure cost per URL moved {fail:+.1f}%. "
            f"Failure memory does not bend the curve either. Same words as "
            f"the rung thesis got: it is dead."
        )
    return "SUPPORTED", (
        f"Cost per URL fell {m:.1f}% while the stateless control moved "
        f"{c:+.1f}%. The cost of failed fetches &mdash; the 80% the rung run "
        f"identified &mdash; fell {fail:.1f}%. {wins_text} Treated cohort "
        f"({pc['treated']['n']} URLs) net {pc['treated']['net']:+.1f} points "
        f"against a placebo cohort of {pc['placebo']['n']} at "
        f"{pc['placebo']['net']:+.1f}."
    )


def tier_table(rows: list[dict], passes: list[int], key: str) -> str:
    tiers = sorted({r["tier"] for r in rows})
    head = "".join(f"<th>p{p}</th>" for p in passes)
    body = []
    for tier in tiers:
        st = group(rows, tier)
        mem = "".join(f"<td>{st.get((p,'memory'),{}).get(key,'-')}</td>" for p in passes)
        ctl = "".join(f"<td>{st.get((p,'control'),{}).get(key,'-')}</td>" for p in passes)
        climb = st.get((passes[0], "memory"), {}).get("climb_rate", 0) or 0
        ok = st.get((passes[0], "memory"), {}).get("success_rate", 0) or 0
        body.append(
            f"<tr><td rowspan='2' class='tier'>{tier}<br>"
            f"<span class='muted'>climb {climb:.0%} &middot; ok {ok:.0%}</span></td>"
            f"<td class='arm mem'>memory</td>{mem}</tr>"
            f"<tr><td class='arm ctl'>control</td>{ctl}</tr>"
        )
    return (f"<table><thead><tr><th>tier</th><th>arm</th>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def chart_block(title, note, stats, passes, labels, key, ylab):
    return f"""<div class="card">
  <h2>{title}</h2>
  {line_chart({a: series(stats, a, key, passes) for a in ("memory", "control")},
              labels, ylab)}
  <div class="legend">
    <span><span class="swatch" style="background:var(--mem)"></span>memory</span>
    <span><span class="swatch" style="background:var(--ctl)"></span>control
      &mdash; fresh database each pass</span>
  </div>
  <p class="note">{note}</p>
</div>"""


def build(report: dict, rows: list[dict]) -> str:
    passes = sorted({r["pass"] for r in rows})
    labels = [f"pass {p}" for p in passes]
    overall = group(rows)
    hard = group(rows, "hard")

    v_cost = judge(overall, passes, "cost_per_url", "cost per URL")
    v_time = judge(overall, passes, "seconds_per_url", "seconds per URL")
    v_try = judge(overall, passes, "attempts_per_url", "attempts per URL")
    v_hard = judge(hard, passes, "seconds_per_url", "seconds per URL on hard targets")

    pc = placebo_check(rows, passes, "seconds_per_url")
    pc_cost = placebo_check(rows, passes, "cost_per_url")
    cfg = report.get("config", {})
    kept_wins, wins_text = win_guard(overall, passes)

    # The naive seconds result looks like a win. It is not, and the placebo
    # group is what proves it: memory "improves" on domains where it provably
    # cannot act. Only the difference between the two cohorts is real, and
    # only on its share of the corpus.
    # Failure memory is judged on cost, against a bar fixed before the data:
    # 20% or it is dead, and no saving counts if it came out of the win rate.
    if any(r.get("capped") for r in rows):
        tag, why = cap_verdict(overall, passes, pc_cost)
    elif pc["placebo"]["net"] >= 5.0 and v_time[0] == "SUPPORTED":
        tag = "NOT SUPPORTED (naive result was confounded)"
        why = (
            f"Seconds per URL appeared to fall {v_time[2]:.1f} points faster than "
            f"the control, but memory improved {pc['placebo']['memory']:.1f}% on "
            f"the {pc['placebo']['n']} URLs whose domains it provably cannot act "
            f"on &mdash; a {pc['placebo']['net']:.1f}-point placebo gap. Subtracting "
            f"it leaves {pc['did']:.1f} points on the {pc['treated']['n']} URLs "
            f"memory can touch, worth about {pc['corpus_effect']:.1f}% corpus-wide. "
            f"Cost per URL moved {v_cost[2]:+.1f} points. The thesis is not "
            f"supported at a scale worth building on."
        )
    else:
        tag, why, _ = max(
            [v_cost, v_time, v_try],
            key=lambda v: {"SUPPORTED": 3, "CONFOUNDED": 2, "CONTROL DRIFT": 1}.get(v[0], 0),
        )

    return f"""<title>Ratchet Memory Validation</title>
<style>
:root {{
  --bg:#fbfaf7; --fg:#1c1a17; --muted:#6b6560; --line:#e2ddd4;
  --card:#ffffff; --mem:#b4532a; --ctl:#7d8a94; --accent:#b4532a;
}}
:root:not([data-theme="light"]) {{
  @media (prefers-color-scheme: dark) {{
    --bg:#14130f; --fg:#eae5dc; --muted:#98918a; --line:#2e2a24;
    --card:#1c1a16; --mem:#e0824f; --ctl:#8d9aa4;
  }}
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg:#14130f; --fg:#eae5dc; --muted:#98918a; --line:#2e2a24;
    --card:#1c1a16; --mem:#e0824f; --ctl:#8d9aa4;
  }}
}}
:root[data-theme="dark"] {{
  --bg:#14130f; --fg:#eae5dc; --muted:#98918a; --line:#2e2a24;
  --card:#1c1a16; --mem:#e0824f; --ctl:#8d9aa4;
}}
* {{ box-sizing:border-box; }}
body {{ background:var(--bg); color:var(--fg); margin:0;
  font:16px/1.6 ui-serif,Georgia,"Iowan Old Style",serif;
  padding:clamp(20px,5vw,64px); max-width:900px; margin-inline:auto; }}
h1 {{ font-size:clamp(28px,5vw,42px); line-height:1.1; margin:0 0 4px;
  letter-spacing:-.02em; }}
.sub {{ color:var(--muted); margin:0 0 34px; font-size:15px; }}
.verdict {{ border:1px solid var(--line); border-left:4px solid var(--accent);
  background:var(--card); padding:20px 24px; margin:0 0 34px; }}
.verdict .tag {{ font:600 13px/1 ui-sans-serif,system-ui,sans-serif;
  letter-spacing:.12em; text-transform:uppercase; color:var(--accent); }}
.verdict p {{ margin:10px 0 0; }}
.card {{ border:1px solid var(--line); background:var(--card);
  padding:20px; margin:0 0 28px; overflow-x:auto; }}
.card h2 {{ font-size:17px; margin:0 0 14px; font-weight:600;
  font-family:ui-sans-serif,system-ui,sans-serif; }}
svg {{ width:100%; height:auto; display:block; }}
.grid {{ stroke:var(--line); stroke-width:1; }}
.tick, .axis {{ fill:var(--muted); font:11px ui-sans-serif,system-ui,sans-serif; }}
.legend {{ display:flex; gap:20px; margin-top:12px;
  font:13px ui-sans-serif,system-ui,sans-serif; color:var(--muted); }}
.swatch {{ display:inline-block; width:22px; height:3px; vertical-align:middle;
  margin-right:7px; }}
table {{ border-collapse:collapse; width:100%;
  font:14px ui-sans-serif,system-ui,sans-serif; }}
th,td {{ border-bottom:1px solid var(--line); padding:8px 10px; text-align:right; }}
th:first-child, td:first-child, td.arm {{ text-align:left; }}
thead th {{ color:var(--muted); font-weight:600; font-size:12px;
  text-transform:uppercase; letter-spacing:.06em; }}
td.tier {{ font-weight:600; vertical-align:top; }}
td.arm.mem {{ color:var(--mem); }}
td.arm.ctl {{ color:var(--ctl); }}
.muted {{ color:var(--muted); font-weight:400; font-size:12px; }}
.note {{ color:var(--muted); font-size:13.5px; margin:12px 0 0; }}
.axes {{ margin:14px 0 0; padding-left:18px;
  font:14px/1.55 ui-sans-serif,system-ui,sans-serif; color:var(--muted); }}
.axes li {{ margin-bottom:4px; }}
.axes b {{ color:var(--fg); font-weight:600; }}
code {{ font:13px ui-monospace,SFMono-Regular,Menlo,monospace;
  background:var(--card); border:1px solid var(--line); padding:1px 5px; }}
</style>

<h1>Does memory make crawling cheaper?</h1>
<p class="sub">Ratchet validation run &middot; {len(rows)//(2*len(passes))} URLs
&middot; {len(passes)} passes &middot; memory arm vs stateless control</p>

<div class="verdict">
  <div class="tag">{tag}</div>
  <p>{why}</p>
  <ul class="axes">
    <li><b>{v_cost[0]}</b> &mdash; {v_cost[1]}</li>
    <li><b>{v_time[0]}</b> &mdash; {v_time[1]}</li>
    <li><b>{v_try[0]}</b> &mdash; {v_try[1]}</li>
    <li><b>{v_hard[0]}</b> &mdash; {v_hard[1]}</li>
  </ul>
</div>

{chart_block("Cost per URL, in rung units",
  "Rung units say which tier was paid for. On a domain that genuinely needs a "
  "browser, the browser is unavoidable &mdash; memory can only save the failed "
  "cheap attempts in front of it, so the ceiling on this metric is low by "
  "construction.", overall, passes, labels, "cost_per_url", "cost/URL")}

{chart_block("Seconds per URL",
  "Where a skipped attempt actually shows up. A failed rung still costs a "
  "connection, a timeout, or a browser launch.",
  overall, passes, labels, "seconds_per_url", "sec/URL")}

{chart_block("Attempts per URL",
  "The most direct reading of the thesis: memory should mean fewer tries to "
  "get the same page.", overall, passes, labels, "attempts_per_url", "tries/URL")}

{chart_block("Hard targets only &mdash; seconds per URL",
  "Memory can only pay off where escalation happens. If the effect is real "
  "anywhere, it is here.", hard, passes, labels, "seconds_per_url", "sec/URL")}

{chart_block("Cost per URL spent on pages that failed",
  "The metric failure memory exists for. 80% of the rung run's bill was climbs "
  "that lost and were forgotten, then paid for again next pass. If capping "
  "works, this line falls and the success rate below does not.",
  overall, passes, labels, "failure_cost_per_url", "wasted cost/URL")}

<div class="card">
  <h2>The kill condition &mdash; did the cap steal wins?</h2>
  <p class="note" style="margin:0 0 14px">Fixed before the run: a cap that
  buys its saving by abandoning winnable pages is not a saving. Checked against
  the stateless control on the same pass, because sites go down on their own.</p>
  <table>
    <thead><tr><th>arm</th>{"".join(f"<th>pass {p} success</th>" for p in passes)}
      </tr></thead>
    <tbody>
      <tr><td class="arm mem">memory</td>{"".join(
        f"<td>{(overall.get((p,'memory'),{}).get('success_rate') or 0):.1%}</td>"
        for p in passes)}</tr>
      <tr><td class="arm ctl">control</td>{"".join(
        f"<td>{(overall.get((p,'control'),{}).get('success_rate') or 0):.1%}</td>"
        for p in passes)}</tr>
      <tr><td class="arm mem">capped URLs</td>{"".join(
        f"<td>{(overall.get((p,'memory'),{}).get('capped_rate') or 0):.1%}</td>"
        for p in passes)}</tr>
    </tbody>
  </table>
  <p class="note"><b>{"PASSED" if kept_wins else "FAILED"}</b> &mdash; {wins_text}</p>
</div>

<div class="card">
  <h2>Placebo test &mdash; is the wall-clock gain real?</h2>
  <p class="note" style="margin:0 0 14px">Memory can only change behaviour on a
  domain whose remembered rung is above the cheapest one. Everywhere else the
  ladder starts at rung 1 no matter what, so those domains are a placebo group:
  any improvement there is the network warming up, not the library working.</p>
  <table>
    <thead><tr><th>cohort</th><th>URLs</th><th>memory</th><th>control</th>
      <th>net</th></tr></thead>
    <tbody>
      <tr><td class="tier">memory can act</td>
        <td>{pc['treated']['n']}</td><td>{pc['treated']['memory']:+.1f}%</td>
        <td>{pc['treated']['control']:+.1f}%</td>
        <td><b>{pc['treated']['net']:+.1f} pts</b></td></tr>
      <tr><td class="tier">placebo &mdash; memory inert</td>
        <td>{pc['placebo']['n']}</td><td>{pc['placebo']['memory']:+.1f}%</td>
        <td>{pc['placebo']['control']:+.1f}%</td>
        <td><b>{pc['placebo']['net']:+.1f} pts</b></td></tr>
    </tbody>
  </table>
  <p class="note">Difference in differences: <b>{pc['did']:+.1f} points</b>,
  on {pc['share']:.1%} of the corpus &mdash; about
  <b>{pc['corpus_effect']:+.1f}%</b> overall. Everything above that is warming.</p>
</div>

<div class="card">
  <h2>Seconds per URL by defence tier</h2>
  {tier_table(rows, passes, "seconds_per_url")}
</div>

<div class="card">
  <h2>Cost per URL by defence tier</h2>
  {tier_table(rows, passes, "cost_per_url")}
</div>

<div class="card">
  <h2>Method</h2>
  <p style="margin:0 0 10px">Both arms fetch an identical URL set in identical
  order, alternating pass by pass so network drift hits both equally. The
  control arm discards its database between passes, which is what every other
  scraper does. Cost is in ratchet rung units &mdash; plain 1.0,
  impersonate 1.2, chrome 25.0 &mdash; and counts failed climbs, since those
  are exactly what memory is meant to stop paying for.</p>
  <p style="margin:0"><code>interval={cfg.get('interval')}s</code>
  <code>timeout={cfg.get('timeout')}s</code>
  <code>max_attempts={cfg.get('max_attempts')}</code>
  <code>ceiling={cfg.get('ceiling')}</code>
  <code>robots.txt obeyed</code></p>
</div>
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="bench/results/report.json")
    ap.add_argument("--rows", default="bench/results/rows.jsonl")
    ap.add_argument("--out", default="bench/results/validation.html")
    args = ap.parse_args()

    data = json.loads(Path(args.report).read_text(encoding="utf-8"))
    rows = load_rows(Path(args.rows))
    Path(args.out).write_text(build(data, rows), encoding="utf-8")

    passes = sorted({r["pass"] for r in rows})
    overall = group(rows)
    for key, label in [
        ("cost_per_url", "cost per URL"),
        ("seconds_per_url", "seconds per URL"),
        ("attempts_per_url", "attempts per URL"),
    ]:
        tag, why, _ = judge(overall, passes, key, label)
        print(f"{tag:<14} {why}")
        for arm in ("memory", "control"):
            print(f"    {arm:8} {series(overall, arm, key, passes)}")
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
