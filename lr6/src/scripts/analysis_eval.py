"""Reliability of the incident analysis: the same requests sent to Gemini several times.

    python scripts/analysis_eval.py [runs] [model] [cases] [variants]
        defaults: 5, GEMINI_MODEL or gemini-3.5-flash-lite, all cases, "earlier,current"
    python scripts/analysis_eval.py 5 gemini-3.5-flash-lite "negative clean,negative after incident" current

The packs of facts are taken from the n8n executions (REST API of the editor): the latest
InstanceDown, ServiceHighLatency of gallery-service and OutboxLag (three real incidents) and
two test alerts of obs_smoke.py (negative cases: nothing abnormal, the expected answer is
"insufficient data"): the latest one before the first real alert of the stack ("negative clean"),
and the latest one that follows a real alert ("negative after incident"). Every case is sent
`runs` times, as the current request (numbered facts marked deviation or normal, JSON schema,
temperature 0, the same check as the workflow) and, unless only "current" is asked, as the
earlier one (the alert and the last 40 log lines, free text).
Scoring is deterministic: the right cause, names that exist nowhere, the automatic check.
The key is read from lr4/.env and never printed; requests are paced, 429 waits.
"""

import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

from obs import N8n

sys.stdout.reconfigure(encoding="utf-8")
RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 5
LAB4_ENV = pathlib.Path(__file__).resolve().parents[3] / "lr4" / ".env"
KEY = next(line.split("=", 1)[1].strip() for line in LAB4_ENV.read_text(encoding="utf-8").splitlines()
           if line.startswith("GEMINI_API_KEY="))
MODEL = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
CHOSEN = sys.argv[3].split(",") if len(sys.argv) > 3 else None
VARIANTS = sys.argv[4].split(",") if len(sys.argv) > 4 else ["earlier", "current"]
PAUSE = 6.0
requests_made = 0

CASES = {  # name: (selector of the pack, the right cause)
    "node down": (lambda j: j["alertname"] == "InstanceDown",
                  lambda t: re.search(r"137|SIGKILL|signal\s*=?\s*9|сигнал\w*\s*=?\s*9|kill|примусов|вбит", t, re.I)),
    "high latency": (lambda j: j["alertname"] == "ServiceHighLatency" and j["service"] == "gallery-service",
                     lambda t: re.search(r"FAULT_DELAY_MS", t)),
    "replication lag": (lambda j: j["alertname"] == "OutboxLag",
                        lambda t: re.search(r"rabbitmq", t, re.I) and re.search(
                            r"недоступ|не відповіда|зупин|не працю|unavailable|down|up\s*=\s*0|up 0", t, re.I)),
    "negative clean": (None, None),
    "negative after incident": (None, None),
}
INSUFFICIENT = re.compile(r"недостатньо|не вистачає|бракує даних|немає даних|insufficient", re.I)
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?::[A-Za-z0-9_]+)+|\b[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}\b")
SERVICE = re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+)*-service\b")


def unflatten(text: str):
    table = json.loads(text)
    cache: dict[int, object] = {}

    def resolve(i: int):
        if i in cache:
            return cache[i]
        v = table[i]
        if isinstance(v, list):
            out: list = []
            cache[i] = out
            out.extend(child(x) for x in v)
            return out
        if isinstance(v, dict):
            obj: dict = {}
            cache[i] = obj
            obj.update({k: child(x) for k, x in v.items()})
            return obj
        cache[i] = v
        return v

    def child(x):
        return resolve(int(x)) if isinstance(x, str) else x

    return resolve(0)


def packs() -> dict[str, dict]:
    """The latest pack of facts of every case, from the item of the node "Build request"."""
    n8n = N8n()
    found: dict[str, dict] = {}
    real_seen = False  # a real alert came before: a later test alert is the case "after incident"
    for summary in sorted(n8n.executions(100), key=lambda e: int(e["id"])):
        run_data = unflatten(n8n.execution(summary["id"])["data"])["resultData"]["runData"]
        for run in run_data.get("Build request", []):
            for branch in (run.get("data") or {}).get("main") or []:
                for item in branch or []:
                    j = {**item["json"], "execution": summary["id"]}
                    if j["alertname"].startswith("ObsSmoke"):
                        if not real_seen:  # the latest test alert before the first real alert
                            found["negative clean"] = j
                        else:
                            found["negative after incident"] = j
                        continue
                    real_seen = True
                    for name, (select, _) in CASES.items():
                        if select and select(j):
                            found[name] = j  # ascending order: the latest wins
    missing = set(CHOSEN or CASES) - set(found)
    if missing:
        raise SystemExit(f"no pack in the n8n executions for: {', '.join(sorted(missing))}")
    return found


def ask(body: dict) -> str:
    """One request to Gemini; on 429 one more after the delay the API asks for."""
    global requests_made
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    for attempt in (1, 2):
        time.sleep(PAUSE)
        requests_made += 1
        req = urllib.request.Request(url, json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                answer = json.load(r)
            parts = answer["candidates"][0]["content"].get("parts", [])
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 1:
                print("  429 from Gemini, waiting 60 s", flush=True)
                time.sleep(60)
                continue
            return f"(request failed: HTTP {e.code})"
    return "(request failed)"


def invented(text: str, pack: dict, context: str) -> list[str]:
    """Metric-like and *-service names that are neither in Prometheus/Loki nor in the request."""
    known = set(pack["metricNames"]) | set(pack["services"])
    names = set(NAME.findall(text)) | set(SERVICE.findall(text))
    return sorted(n for n in names if n not in known and n not in context)


def check(text: str, pack: dict) -> tuple[dict | None, list[str]]:
    """The same rules as the node "Validate answer" of the workflow."""
    try:
        r = json.loads(text)
    except json.JSONDecodeError:
        return None, ["not JSON"]
    errors = []
    ids = {f["id"] for f in pack["facts"]}
    body = "\n".join([r.get("cause", ""), *r.get("checks", []), r.get("missing", "")])
    cited = set(r.get("evidence", [])) | set(re.findall(r"\bE\d+\b", body))
    if cited - ids:
        errors.append(f"unknown fact ids {sorted(cited - ids)}")
    if r.get("confidence") != "insufficient" and not set(r.get("evidence", [])) - {"E1"}:
        errors.append("cause without facts besides the alert")
    status = {f["id"]: f.get("status") for f in pack["facts"]}
    deviations = [i for i, st in status.items() if st == "deviation"]
    if not deviations and r.get("confidence") != "insufficient":
        errors.append("no deviation besides E1, the confidence must be insufficient")
    elif r.get("confidence") in ("medium", "high") and not any(status.get(i) == "deviation" for i in r.get("evidence", [])):
        errors.append("medium/high without a deviation in the evidence")
    if r.get("confidence") == "insufficient":
        if not r.get("cause", "").strip().lower().startswith("недостатньо даних"):
            errors.append("insufficient without 'недостатньо даних'")
        if not r.get("checks"):
            errors.append("insufficient without checks")
    facts = "\n".join(f["text"] for f in pack["facts"])
    bad = invented(body, pack, facts)
    if bad:
        errors.append(f"unknown names {bad}")
    if not re.search(r"[а-яіїєґ]", r.get("cause", ""), re.IGNORECASE):
        errors.append("cause not in Ukrainian")
    if len(r.get("checks", [])) > 3:
        errors.append("more than three checks")
    return r, errors


def main() -> None:
    print(f"model {MODEL}, {RUNS} runs per case, "
          f"requests {', '.join(VARIANTS)}, pause {PAUSE:.0f} s")
    selected = {k: v for k, v in packs().items() if CHOSEN is None or k in CHOSEN}
    rows = []
    for name, pack in selected.items():
        right_cause = CASES[name][1]
        runs = RUNS
        print(f"\n=== {name}: {pack['alertname']} of {pack['service']}, n8n execution {pack['execution']}, "
              f"{len(pack['facts'])} facts")
        for f in pack["facts"]:
            print(f"  {f['id']} [{f['kind']}; {f.get('status', '-')}] {f['text'][:150]}")
        for variant, body in (("earlier", pack["legacyRequest"]), ("current", pack["request"])):
            if variant not in VARIANTS:
                continue
            right = with_invented = passed = 0
            for i in range(1, runs + 1):
                text = ask(body)
                if variant == "current":
                    r, errors = check(text, pack)
                    passed += not errors
                    cause = r.get("cause", "") if r else text
                    names = invented(text, pack, json.dumps(pack["facts"], ensure_ascii=False))
                    ok = (r is not None and r.get("confidence") == "insufficient") if name.startswith("negative") \
                        else bool(r and r.get("confidence") != "insufficient" and right_cause(cause))
                    shown = f"[{r.get('confidence') if r else '-'}] {cause}"
                else:
                    errors = []
                    prompt = body["contents"][0]["parts"][0]["text"] + body["systemInstruction"]["parts"][0]["text"]
                    names = invented(text, pack, prompt)
                    ok = bool(INSUFFICIENT.search(text)) if name.startswith("negative") else bool(right_cause(text))
                    shown = " ".join(text.split())
                right += ok
                with_invented += bool(names)
                print(f"  {variant} run {i}: {'right' if ok else 'WRONG'}"
                      + (f", invented {names}" if names else "") + (f", check failed: {errors}" if errors else "")
                      + f"\n    {shown[:300]}", flush=True)
            rows.append((name, variant, runs, right, with_invented, passed if variant == "current" else None))
    print("\n| incident | request | runs | right cause | with invented names | passed the check |")
    print("|---|---|---|---|---|---|")
    for name, variant, runs, right, inv, passed in rows:
        print(f"| {name} | {variant} | {runs} | {right} | {inv} | {'-' if passed is None else passed} |")
    print(f"\nrequests to Gemini made by this run: {requests_made}")


if __name__ == "__main__":
    main()
