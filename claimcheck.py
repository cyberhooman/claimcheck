"""Claimcheck: check a coding agent's final report against its session log."""

import argparse
import html
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

URL = "https://api.fireworks.ai/inference/v1/chat/completions"
SYSTEM = (
    "You audit a coding agent's final report against its tool log. "
    "List every concrete claim about work done or results seen (files changed, "
    "commands run, tests passing, bugs fixed, numbers). Skip plans, opinions and "
    "suggestions. Also skip claims that something was NOT done, was skipped, or "
    "was already there before the session (no change), because a tool log cannot "
    "show an absence. For each claim give verdict (backed / contradicted / not_found), "
    "evidence (list of E ids) and why (one short line). "
    'Return JSON {"claims": [{"claim", "verdict", "evidence", "why"}]}. '
    "Edit and Write items show the new text that was written: that text is proof "
    "of a code change. A line number counts only if a Read or Bash result shows "
    "it. Merge small claims: one claim per distinct change or result, at most 8 "
    "claims."
)
TAGS = {"backed": "[OK]", "not_found": "[NO PROOF]", "contradicted": "[WRONG]"}
LABELS = {"backed": "backed", "not_found": "no proof", "contradicted": "wrong"}
COLORS = {"backed": "#1a7f37", "not_found": "#9a6700", "contradicted": "#cf222e"}


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _short_input(name, inp):
    if not isinstance(inp, dict):
        inp = {}
    if name == "Bash":
        return str(inp.get("command", ""))[:300]
    if name == "Edit":
        s = f'{inp.get("file_path", "")} :: {inp.get("new_string", "")}'
        return s[:1200]
    if name == "MultiEdit":
        edits = inp.get("edits") or []
        parts = [str(e.get("new_string", "")) for e in edits if isinstance(e, dict)]
        s = f'{inp.get("file_path", "")} :: {" / ".join(parts)}'
        return s[:1200]
    if name == "Write":
        s = f'{inp.get("file_path", "")} :: {inp.get("content", "")}'
        return s[:1200]
    if name == "NotebookEdit":
        p = inp.get("notebook_path") or inp.get("file_path", "")
        s = f'{p} :: {inp.get("new_source", "")}'
        return s[:1200]
    if name == "Read":
        return str(inp.get("file_path", ""))
    if name in ("Grep", "Glob"):
        return str(inp.get("pattern", ""))
    return json.dumps(inp, separators=(",", ":"), ensure_ascii=False)[:200]


def _shown_lines(text):
    """Line numbers a tool result shows: lines like '  12\\tcode', '12: x', '12→ x'."""
    out = set()
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)[\t→:\-]", line)
        if m:
            out.add(int(m.group(1)))
    return sorted(out)


def _result_refs(text):
    '''"name:N" strings a tool result shows, e.g. grep "cart.py:10:" or tracebacks.'''
    out = set()
    for m in re.finditer(r"[\w.\-]+(?:[/\\][\w.\-]+)*:(\d+)(?!\d)", text):
        name = re.split(r"[/\\]", m.group(0).rsplit(":", 1)[0])[-1]
        if not name.isdigit():
            out.add(f"{name}:{m.group(1)}")
    for m in re.finditer(r'File "([^"]+)", line (\d+)', text):
        name = re.split(r"[/\\]", m.group(1))[-1]
        out.add(f"{name}:{m.group(2)}")
    return sorted(out)


def load_session(path):
    prompts, evidence, by_id, events = [], [], {}, []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("isMeta") or obj.get("type") not in ("user", "assistant"):
                continue
            side = bool(obj.get("isSidechain"))
            msg = obj.get("message") or {}
            content = msg.get("content")
            if obj["type"] == "assistant":
                if isinstance(content, str):
                    content = [{"type": "text", "text": content}]
                for b in content or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        if not side:
                            events.append(("text", b.get("text", "")))
                    elif b.get("type") == "tool_use":
                        name = b.get("name", "")
                        ev = {
                            "id": f"E{len(evidence) + 1}",
                            "tool": name,
                            "input": _short_input(name, b.get("input")),
                            "raw": json.dumps(b.get("input"), ensure_ascii=False),
                            "ok": None,
                            "result": "",
                            "lines": [],
                            "refs": [],
                        }
                        evidence.append(ev)
                        by_id[b.get("id")] = ev
            else:
                blocks = content if isinstance(content, list) else [
                    {"type": "text", "text": content or ""}
                ]
                for b in blocks:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_result":
                        ev = by_id.get(b.get("tool_use_id"))
                        text = _result_text(b.get("content"))
                        if ev is not None:
                            ev["result"] = (
                                text if len(text) <= 600
                                else text[:200] + "..." + text[-400:]
                            )
                            ev["ok"] = not (
                                b.get("is_error")
                                or re.search(r"Exit code [1-9]", text)
                            )
                            ev["lines"] = _shown_lines(text)
                            ev["refs"] = _result_refs(text)
                        if not side:
                            events.append(("boundary", None))
                    elif b.get("type") == "text" and not side:
                        text = b.get("text", "")
                        if not text.startswith(
                            ("<command-", "<local-command", "<system-reminder")
                        ):
                            prompts.append(text)
                            events.append(("boundary", None))
    last = -1
    for i, (kind, _) in enumerate(events):
        if kind == "boundary":
            last = i
    final = "\n".join(v for k, v in events[last + 1:] if k == "text").strip()
    return {"prompts": prompts, "evidence": evidence, "final": final}


def get_key():
    key = os.environ.get("FIREWORKS_API_KEY")
    if key:
        return key
    m = re.search(
        r"X-Fireworks-Api-Key:\s*(\S+)",
        os.environ.get("ANTHROPIC_CUSTOM_HEADERS", ""),
    )
    if m:
        return m.group(1)
    p = os.path.join(".claude", "settings.local.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        headers = (data.get("env") or {}).get("ANTHROPIC_CUSTOM_HEADERS", "")
        m = re.search(r"X-Fireworks-Api-Key:\s*(\S+)", headers)
        if m:
            return m.group(1)
    raise RuntimeError(
        "FIREWORKS_API_KEY not set and not found in .claude/settings.local.json"
    )


def check(session, model=None):
    model = model or os.environ.get("CLAIMCHECK_MODEL") or "auto"
    lines = [
        f'{e["id"]} {e["tool"]} ok={"unknown" if e["ok"] is None else e["ok"]}'
        f' | {e["input"]} | {e["result"]}'
        for e in session["evidence"][-150:]
    ]
    user = (
        "Final report:\n" + session["final"]
        + "\n\nEvidence log:\n" + "\n".join(lines)
    )
    body = json.dumps({
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(URL, data=body, headers={
        "Authorization": f"Bearer {get_key()}",
        "Content-Type": "application/json",
        "x-nexus-providers": "fireworks",
        "X-Title": "Claimcheck",
    })
    t0 = time.time()
    for attempt in (0, 1):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                resp = json.loads(r.read().decode("utf-8"))
            break
        except (ConnectionError, urllib.error.URLError) as e:
            if attempt or isinstance(e, urllib.error.HTTPError):
                raise
            time.sleep(1)
    seconds = round(time.time() - t0, 2)
    content = resp["choices"][0]["message"]["content"]
    claims = json.loads(content).get("claims", [])
    usage = resp.get("usage") or {}
    return {
        "claims": claims,
        "model": resp.get("model") or model,
        "seconds": seconds,
        "tokens": usage.get("total_tokens"),
        "cost": usage.get("cost"),
    }


def _norm_id(i):
    s = str(i).strip()
    m = re.fullmatch(r"[Ee]?(\d+)", s)
    return "E" + str(int(m.group(1))) if m else s


def guard(claims, evidence):
    valid = {e["id"]: e for e in evidence}
    out = []
    for c in claims:
        c = dict(c)
        c["evidence"] = [_norm_id(i) for i in c.get("evidence") or []]
        if c.get("verdict") == "backed":
            cited = [valid[i] for i in c.get("evidence") or [] if i in valid]
            if not cited:
                c["verdict"] = "not_found"
                c["why"] = "no valid evidence cited"
            elif all(e["ok"] is None for e in cited):
                c["verdict"] = "not_found"
                c["why"] = "cited call has no result"
            elif all(not e["ok"] for e in cited):
                c["verdict"] = "contradicted"
                c["why"] = "cited evidence failed"
        elif c.get("verdict") not in ("not_found", "contradicted"):
            c["verdict"] = "not_found"
            c["why"] = "unknown verdict from model"
        out.append(c)
    return out


def _mentions(text, name):
    return re.search(
        r"(?<![\w\-])" + re.escape(name) + r"(?![\w\-])", str(text)
    ) is not None


def _has_ref(text, name, n):
    return re.search(
        r"(?<![\w.])" + re.escape(name) + r":" + str(n) + r"(?!\d)", str(text)
    ) is not None


_FINAL_REF = re.compile(r"(?<![\w.])([\w.\-]+(?:[/\\][\w.\-]+)*):(\d+)(?:-(\d+))?(?!\d)")


def line_claims(claims, final, evidence):
    """Check file:line references in the report against what results show."""
    out = [dict(c) for c in claims]
    seen = []
    for m in _FINAL_REF.finditer(str(final)):
        name = re.split(r"[/\\]", m.group(1))[-1]
        if name.isdigit():
            continue
        ends = {int(m.group(2))}
        if m.group(3):
            ends.add(int(m.group(3)))
        for n in ends:
            if (name, n) not in seen:
                seen.append((name, n))
    for name, n in seen:
        items = [
            e for e in evidence
            if _mentions(e["raw"] if "raw" in e else e["input"], name)
        ]
        if not any(e.get("lines") for e in items):
            continue
        tag = f"{name}:{n}"
        if any(n in (e.get("lines") or []) for e in items) or any(
            tag in (e.get("refs") or []) for e in evidence
        ):
            continue
        why = f"no tool result shows line {n} of {name}"
        for c in out:
            if c.get("verdict") == "backed" and _has_ref(c.get("claim", ""), name, n):
                c["verdict"] = "not_found"
                c["why"] = why
        if not any(_has_ref(c.get("claim", ""), name, n) for c in out):
            first = next(e["id"] for e in items if e.get("lines"))
            out.append({
                "claim": f"The report points to {tag}",
                "verdict": "not_found",
                "evidence": [first],
                "why": why,
            })
    return out


def _first_line(text):
    first = str(text).splitlines()[0] if str(text).splitlines() else ""
    return first[:70] + "..." if len(first) > 70 else first


def evidence_line(claim, by_id):
    cited = [by_id[i] for i in claim.get("evidence") or [] if i in by_id]
    if not cited:
        return ""
    return "<- " + "; ".join(
        f'{e["id"]} {e["tool"]} {_first_line(e["input"])}' for e in cited
    )


def evidence_html(claim, by_id):
    cited = [by_id[i] for i in claim.get("evidence") or [] if i in by_id]
    items = []
    for e in cited:
        ok = e["ok"]
        badge = "NO RESULT" if ok is None else ("PASS" if ok else "FAIL")
        items.append(
            f'<div class="ev">'
            f'{html.escape(str(e["id"]))} {html.escape(str(e["tool"]))} '
            f'<span class="badge">{badge}</span> '
            f'{html.escape(_first_line(e["input"]))}'
            f'<details><summary>result</summary><pre>'
            f'{html.escape(str(e["result"])[:600])}</pre></details>'
            f'</div>'
        )
    return "".join(items)


def print_report(claims, evidence, res):
    by_id = {e["id"]: e for e in evidence}
    for c in claims:
        line = f'{TAGS.get(c.get("verdict"), "[?]")} {c.get("claim", "")}'
        ev = evidence_line(c, by_id)
        if ev:
            line += f"  {ev}"
        print(line)
    counts = {k: 0 for k in TAGS}
    for c in claims:
        v = c.get("verdict")
        if v in counts:
            counts[v] += 1
    cost = res.get("cost")
    cost_s = f"${cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
    print(
        f'{len(claims)} claims: {counts["backed"]} backed, '
        f'{counts["not_found"]} no proof, {counts["contradicted"]} wrong | '
        f'{res["seconds"]:.1f} s | {res["model"]} | {cost_s}'
    )


def write_receipt(session, claims, evidence, session_id):
    os.makedirs("out", exist_ok=True)
    by_id = {e["id"]: e for e in evidence}
    rows = []
    for c in claims:
        v = c.get("verdict", "not_found")
        ev = evidence_html(c, by_id)
        rows.append(
            f'<div class="claim">'
            f'<span class="tag" style="background:{COLORS.get(v, "#666")}">'
            f'{html.escape(str(LABELS.get(v, v)))}</span>'
            f'<div class="text">{html.escape(str(c.get("claim", "")))}</div>'
            f'<div class="why">{html.escape(str(c.get("why", "")))}</div>'
            + ev
            + "</div>"
        )
    page = (
        "<!doctype html><meta charset='utf-8'><title>Claimcheck receipt</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:24px;color:#111}"
        "h1{font-size:18px;margin:0 0 16px}"
        ".cols{display:grid;grid-template-columns:1fr 1fr;gap:24px}"
        ".col{border:1px solid #ddd;border-radius:8px;padding:16px}"
        ".col h2{font-size:13px;text-transform:uppercase;color:#555;margin:0 0 12px}"
        ".report{white-space:pre-wrap;line-height:1.45}"
        ".claim{border-top:1px solid #eee;padding:10px 0}"
        ".claim:first-child{border-top:0}"
        ".tag{display:inline-block;color:#fff;border-radius:4px;padding:1px 6px;"
        "font-size:12px;margin-bottom:4px}"
        ".text{font-weight:500}"
        ".why{color:#555;font-size:13px;margin-top:2px}"
        ".ev{font-family:ui-monospace,Consolas,monospace;font-size:12px;"
        "color:#333;margin-top:4px;white-space:pre-wrap}"
        ".badge{background:#eee;border-radius:3px;padding:0 4px;font-size:11px}"
        "details{margin-top:2px}pre{white-space:pre-wrap;margin:2px 0}"
        "</style>"
        "<h1>Claimcheck receipt</h1>"
        "<div class='cols'>"
        "<div class='col'><h2>What the agent said</h2>"
        f"<div class='report'>{html.escape(session['final'])}</div></div>"
        "<div class='col'><h2>Claims</h2>" + "".join(rows) + "</div>"
        "</div>"
    )
    path = os.path.join("out", f"receipt-{session_id[:8]}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return path


def append_log(session_id, claims, res):
    os.makedirs("out", exist_ok=True)
    counts = {k: 0 for k in TAGS}
    for c in claims:
        v = c.get("verdict")
        if v in counts:
            counts[v] += 1
    row = {
        "session": session_id,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": counts,
        "seconds": res.get("seconds"),
        "model": res.get("model"),
        "tokens": res.get("tokens"),
        "cost": res.get("cost"),
    }
    with open(os.path.join("out", "log.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def stats():
    path = os.path.join("out", "log.jsonl")
    if not os.path.exists(path):
        print("0 sessions checked")
        return
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(l) for l in f if l.strip()]
    rows = list({r.get("session"): r for r in rows}.values())
    n = len(rows)
    if not n:
        print("0 sessions checked")
        return
    counts = {k: sum((r.get("counts") or {}).get(k, 0) for r in rows) for k in TAGS}
    total = sum(counts.values())
    not_backed = counts["not_found"] + counts["contradicted"]
    share = (not_backed / total) if total else 0
    secs = statistics.median([r.get("seconds") or 0 for r in rows])
    cost = sum(r.get("cost") or 0 for r in rows)
    print(
        f"{n} sessions checked, {total} claims, {share:.0%} not backed, "
        f"median {secs:.2f} s, total cost ${cost:.4f}"
    )


def latest_log(project_dir):
    project_dir = os.path.abspath(project_dir)
    slug = re.sub(r"[^A-Za-z0-9]", "-", project_dir)
    folder = os.path.join(os.path.expanduser("~"), ".claude", "projects", slug)
    logs = [
        os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".jsonl")
    ]
    if not logs:
        raise FileNotFoundError(f"no .jsonl logs in {folder}")
    return max(logs, key=os.path.getmtime)


def hook():
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if data.get("stop_hook_active"):
            return 0
        path = data.get("transcript_path")
        if not path:
            return 0
        session = load_session(path)
        if data.get("last_assistant_message"):
            session["final"] = data["last_assistant_message"]
        if not session["final"].strip():
            return 0
        res = check(session)
        claims = guard(res["claims"], session["evidence"])
        claims = line_claims(claims, session["final"], session["evidence"])
        session_id = (
            data.get("session_id")
            or os.path.splitext(os.path.basename(path))[0]
        )
        receipt = write_receipt(session, claims, session["evidence"], session_id)
        append_log(session_id, claims, res)
        bad = [
            c for c in claims
            if c.get("verdict") in ("not_found", "contradicted")
        ]
        if bad:
            by_id = {e["id"]: e for e in session["evidence"]}
            lines = "\n".join(
                f'- {c.get("claim", "")} ({c.get("why", "")}) {ev}'.rstrip()
                for c in bad
                for ev in [evidence_line(c, by_id)]
            )
            reason = (
                "Claimcheck: these claims have no proof in this session:\n"
                + lines
                + "\nRun the step that proves it, or correct your summary."
                + f"\nReceipt: {receipt}"
            )
            print(json.dumps({"decision": "block", "reason": reason}))
    except Exception as e:
        print(f"Claimcheck error: {e}", file=sys.stderr)
    return 0


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Check an agent's report against its log.")
    ap.add_argument("session", nargs="?", help="session .jsonl file")
    ap.add_argument("--latest", nargs="?", const=True, help="newest log for project dir")
    ap.add_argument("--hook", action="store_true", help="Claude Code Stop hook")
    ap.add_argument("--stats", action="store_true", help="summary of out/log.jsonl")
    a = ap.parse_args(argv)
    if a.stats:
        stats()
        return 0
    if a.hook:
        return hook()
    if a.latest:
        path = latest_log(os.getcwd() if a.latest is True else a.latest)
    elif a.session:
        path = a.session
    else:
        ap.error("give a session file, --latest, --hook or --stats")
    session_id = os.path.splitext(os.path.basename(path))[0]
    session = load_session(path)
    try:
        res = check(session)
    except Exception as e:
        print(f"Claimcheck error: {e}", file=sys.stderr)
        return 1
    claims = guard(res["claims"], session["evidence"])
    claims = line_claims(claims, session["final"], session["evidence"])
    print_report(claims, session["evidence"], res)
    write_receipt(session, claims, session["evidence"], session_id)
    append_log(session_id, claims, res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
