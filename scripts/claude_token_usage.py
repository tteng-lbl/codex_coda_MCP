#!/usr/bin/env python3
"""Weekly Claude Code token usage, mirroring the Codex rollout report.

Derived from local ~/.claude/projects/**/*.jsonl session transcripts. Each
assistant message carries a per-API-call `usage` block (input, output,
cache-creation, cache-read tokens). Calls are deduplicated by
(message.id, requestId) so transcripts re-copied by resumed/forked sessions
are not double counted. Each session's summed usage is assigned to the
Pacific-local, Sunday-based week in which the session finished (its last
timestamp), matching the Codex report's session-finish bucketing.

Note the Codex report reads a *cumulative* counter and takes its max; Claude
Code logs *incremental* per-call usage, so here we sum deduped calls. The
resulting session totals are equivalent.

Caveat: sessions run remotely (Claude Code on the web / GitHub Actions) never
touch ~/.claude/projects, so a local scan undercounts those.

Usage:
    python3 claude_token_usage.py [--claude-dir ~/.claude] [--weeks 12]
                                  [--html usage.html]
"""

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def parse_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def week_start_of(dt_utc):
    """Sunday (Pacific-local) beginning the week containing dt_utc."""
    local = dt_utc.astimezone(PACIFIC).date()
    return local - timedelta(days=(local.weekday() + 1) % 7)


def scan_sessions(projects_dir):
    """Return {session_key: {"end": datetime, "usage": {...}}}."""
    sessions = {}
    seen_calls = set()
    for path in sorted(projects_dir.rglob("*.jsonl")):
        for line in path.read_text(errors="replace").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = parse_timestamp(entry.get("timestamp"))
            if ts is None:
                continue
            session_key = entry.get("sessionId") or str(path)
            record = sessions.setdefault(
                session_key,
                {"end": ts, "usage": defaultdict(int)},
            )
            if ts > record["end"]:
                record["end"] = ts

            message = entry.get("message") or {}
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            call_id = (
                message.get("id"),
                entry.get("requestId") or entry.get("uuid"),
            )
            if call_id in seen_calls:
                continue
            seen_calls.add(call_id)
            for field in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            ):
                record["usage"][field] += usage.get(field) or 0
    return sessions


def bucket_by_week(sessions, weeks):
    today_week = week_start_of(datetime.now(timezone.utc))
    starts = [today_week - timedelta(weeks=i) for i in range(weeks - 1, -1, -1)]
    buckets = {
        s: {"sessions": 0, "input": 0, "output": 0, "cache_create": 0, "cache_read": 0}
        for s in starts
    }
    for record in sessions.values():
        week = week_start_of(record["end"])
        bucket = buckets.get(week)
        if bucket is None:
            continue
        usage = record["usage"]
        if not sum(usage.values()):
            continue
        bucket["sessions"] += 1
        bucket["input"] += usage["input_tokens"]
        bucket["output"] += usage["output_tokens"]
        bucket["cache_create"] += usage["cache_creation_input_tokens"]
        bucket["cache_read"] += usage["cache_read_input_tokens"]
    return starts, buckets


def total_tokens(bucket):
    return bucket["input"] + bucket["output"] + bucket["cache_create"] + bucket["cache_read"]


def fmt_m(n):
    return f"{n / 1e6:.2f}M"


def print_report(starts, buckets, weeks):
    grand = {"sessions": 0, "input": 0, "output": 0, "cache_create": 0, "cache_read": 0}
    for bucket in buckets.values():
        for key in grand:
            grand[key] += bucket[key]

    grand_total = total_tokens(grand)
    total_input = grand["input"] + grand["cache_create"] + grand["cache_read"]
    cached_share = grand["cache_read"] / total_input * 100 if total_input else 0.0
    peak_start = max(starts, key=lambda s: total_tokens(buckets[s]))
    latest_start = starts[-1]

    print(f"Weekly Claude Code token usage over the past {weeks} weeks")
    print(f"{weeks}-WEEK TOTAL  {fmt_m(grand_total):>12}  ({grand_total:,} tokens, "
          f"{grand['sessions']} sessions)")
    print(f"LATEST WEEK    {fmt_m(total_tokens(buckets[latest_start])):>12}  "
          f"(week of {latest_start})")
    print(f"PEAK WEEK      {fmt_m(total_tokens(buckets[peak_start])):>12}  "
          f"(week of {peak_start})")
    print(f"CACHED SHARE   {cached_share:>11.1f}%  (cache reads / total input)")
    print()
    header = (f"{'WEEK START':<12} {'WEEK END':<12} {'SESSIONS':>8} "
              f"{'TOTAL TOKENS':>16} {'CACHED INPUT':>16} {'OUTPUT':>12}")
    print(header)
    print("-" * len(header))
    for start in starts:
        bucket = buckets[start]
        print(f"{start!s:<12} {start + timedelta(days=6)!s:<12} "
              f"{bucket['sessions']:>8} {total_tokens(bucket):>16,} "
              f"{bucket['cache_read']:>16,} {bucket['output']:>12,}")


def write_html(path, starts, buckets, weeks):
    totals = [total_tokens(buckets[s]) for s in starts]
    grand_total = sum(totals)
    grand_sessions = sum(buckets[s]["sessions"] for s in starts)
    total_input = sum(
        buckets[s]["input"] + buckets[s]["cache_create"] + buckets[s]["cache_read"]
        for s in starts
    )
    cache_read = sum(buckets[s]["cache_read"] for s in starts)
    cached_share = cache_read / total_input * 100 if total_input else 0.0
    peak_idx = max(range(len(starts)), key=lambda i: totals[i])

    width, height, pad = 1040, 320, 50
    peak = max(totals) or 1
    points = []
    for i, value in enumerate(totals):
        x = pad + i * (width - 2 * pad) / max(len(totals) - 1, 1)
        y = height - pad - value / peak * (height - 2 * pad)
        points.append((x, y))
    polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area = (f"{points[0][0]:.1f},{height - pad} " + polyline +
            f" {points[-1][0]:.1f},{height - pad}")
    circles = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#fdfcf7" '
        f'stroke="#1d5c3f" stroke-width="2.5"/>' for x, y in points)
    labels = "".join(
        f'<text x="{x:.1f}" y="{height - pad + 20}" text-anchor="middle" '
        f'font-size="11" fill="#6b6b60">'
        f'{starts[i].strftime("%b %-d")}</text>'
        for i, (x, _) in enumerate(points) if len(starts) <= 13 or i % 2 == 0)

    rows = "".join(
        f"<tr><td>{s}</td><td>{s + timedelta(days=6)}</td>"
        f"<td>{buckets[s]['sessions']}</td>"
        f"<td>{total_tokens(buckets[s]):,}</td>"
        f"<td>{buckets[s]['cache_read']:,}</td></tr>"
        for s in starts)

    html = f"""<!doctype html><html><head><meta charset="utf-8">
<title>Claude Code weekly token usage</title>
<style>
 body {{ font-family: Georgia, serif; background: #faf7f0; color: #26261f;
        max-width: 1100px; margin: 2rem auto; padding: 0 1rem; }}
 h1 {{ font-size: 2.4rem; margin-bottom: .2rem; }}
 p.note {{ color: #6b6b60; max-width: 44rem; }}
 .cards {{ display: flex; gap: 1rem; flex-wrap: wrap; margin: 1.5rem 0; }}
 .card {{ background: #fdfcf7; border-radius: 12px; padding: 1rem 1.4rem;
         box-shadow: 0 1px 4px rgba(0,0,0,.08); flex: 1; min-width: 190px; }}
 .card .label {{ font-size: .75rem; letter-spacing: .08em; color: #6b6b60;
                text-transform: uppercase; }}
 .card .value {{ font-size: 1.7rem; font-weight: bold; }}
 .card .sub {{ font-size: .85rem; color: #6b6b60; }}
 .panel {{ background: #fdfcf7; border-radius: 12px; padding: 1.2rem;
          box-shadow: 0 1px 4px rgba(0,0,0,.08); margin-bottom: 1.5rem; }}
 table {{ width: 100%; border-collapse: collapse; font-size: .95rem; }}
 th {{ text-align: left; font-size: .75rem; letter-spacing: .08em;
      color: #6b6b60; text-transform: uppercase; }}
 th, td {{ padding: .55rem .4rem; border-bottom: 1px solid #edeae0; }}
</style></head><body>
<h1>Weekly token usage over the past {weeks} weeks.</h1>
<p class="note">Derived from local <code>~/.claude/projects/**/*.jsonl</code>
transcripts. Per-API-call usage blocks are deduplicated by message and request
id, summed per session, and assigned to the Pacific-local week where the
session finished. Remote (web) sessions are not included.</p>
<div class="cards">
 <div class="card"><div class="label">{weeks}-week total</div>
  <div class="value">{fmt_m(grand_total)}</div>
  <div class="sub">{grand_total:,} total tokens</div></div>
 <div class="card"><div class="label">Latest week</div>
  <div class="value">{fmt_m(totals[-1])}</div>
  <div class="sub">Week of {starts[-1]}</div></div>
 <div class="card"><div class="label">Peak week</div>
  <div class="value">{fmt_m(totals[peak_idx])}</div>
  <div class="sub">Week of {starts[peak_idx]}</div></div>
 <div class="card"><div class="label">Cached share</div>
  <div class="value">{cached_share:.1f}%</div>
  <div class="sub">Cached input / total input</div></div>
</div>
<div class="panel">
 <strong>Weekly total tokens</strong>
 <span style="float:right;color:#6b6b60">{grand_sessions} sessions across
 trailing {weeks} Sunday-based weeks</span>
 <svg viewBox="0 0 {width} {height}" width="100%">
  <polygon points="{area}" fill="#1d5c3f" opacity="0.15"/>
  <polyline points="{polyline}" fill="none" stroke="#1d5c3f" stroke-width="3"/>
  {circles}{labels}
 </svg>
</div>
<div class="panel">
 <strong>Weekly ledger</strong>
 <table><tr><th>Week start</th><th>Week end</th><th>Sessions</th>
 <th>Total tokens</th><th>Cached input</th></tr>{rows}</table>
</div>
</body></html>"""
    Path(path).write_text(html)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude-dir", default="~/.claude",
                        help="Claude Code config dir (default: ~/.claude)")
    parser.add_argument("--weeks", type=int, default=12,
                        help="Trailing weeks to report (default: 12)")
    parser.add_argument("--html", metavar="FILE",
                        help="Also write a self-contained HTML dashboard")
    args = parser.parse_args()

    projects_dir = Path(args.claude_dir).expanduser() / "projects"
    if not projects_dir.is_dir():
        sys.exit(f"error: {projects_dir} not found — is Claude Code installed "
                 "and has it been used locally?")

    sessions = scan_sessions(projects_dir)
    starts, buckets = bucket_by_week(sessions, args.weeks)
    print_report(starts, buckets, args.weeks)
    if args.html:
        write_html(args.html, starts, buckets, args.weeks)
        print(f"\nWrote HTML dashboard to {args.html}")


if __name__ == "__main__":
    main()
