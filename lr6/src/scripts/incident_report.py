"""What the incident workflow did: n8n executions (from the REST API of the editor) and the
issues in Gitea with bodies and comments.

    python scripts/incident_report.py executions [N]   last N executions (default 30), node by node
    python scripts/incident_report.py issues            every issue of ops/incidents
    python scripts/incident_report.py gemini            requests to Gemini made by the workflow

Execution data of n8n is serialized with "flatted" (an array where strings are references);
it is decoded here. Request headers (the API key) are not part of the execution data.
"""

import json
import sys
from datetime import UTC, datetime

from obs import N8n, gitea, issues

sys.stdout.reconfigure(encoding="utf-8")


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


def items(run: dict) -> list[dict]:
    main = (run.get("data") or {}).get("main") or []
    return [i["json"] for branch in main if branch for i in branch]


def describe(n8n: N8n, execution_id: str) -> tuple[dict, dict]:
    e = n8n.execution(execution_id)
    return e, unflatten(e["data"])["resultData"]["runData"]


def executions(limit: int) -> None:
    n8n = N8n()
    for summary in sorted(n8n.executions(limit), key=lambda e: int(e["id"])):
        e, run_data = describe(n8n, summary["id"])
        print(f"execution {e['id']}: {e['status']}, mode {e['mode']}, started {e['startedAt']}, "
              f"stopped {e['stoppedAt']}")
        order = sorted(run_data.items(), key=lambda kv: kv[1][0]["startTime"])
        for name, runs in order:
            out = [j for r in runs for j in items(r)]
            error = next((r["error"].get("message") for r in runs if r.get("error")), None)
            note = ""
            if name == "Alerts to items":
                note = "; ".join(f"{j['alertname']} {j['status']} {j['service']} {j['instance']} "
                                 f"fp={j['fingerprint']}" for j in out)
            elif name == "Match by fingerprint":
                note = "; ".join(f"{j['alertname']} -> {j['action']}"
                                 + (f" #{j['issueNumber']}" if j.get("issueNumber") else "") for j in out)
            elif name == "Collect facts":
                note = "; ".join(f"{len(j['facts'])} facts ({', '.join(sorted({f['kind'] for f in j['facts']}))})"
                                 for j in out)
            elif name == "Build request":
                note = "; ".join(f"llm={j['llm']}" + (f" ({j['skipped']})" if j.get("skipped") else "")
                                 + f", request {len(json.dumps(j['request'], ensure_ascii=False))} chars" for j in out)
            elif name in ("Ask Gemini", "Ask Gemini again"):
                for j in out:
                    if "error" in j:
                        note = f"error: {j['error'].get('message', j['error'])}"
                    else:
                        u = j.get("usageMetadata", {})
                        note = (f"model {j.get('modelVersion')}, tokens prompt {u.get('promptTokenCount')}, "
                                f"output {u.get('candidatesTokenCount')}, thoughts {u.get('thoughtsTokenCount')}, "
                                f"finish {j['candidates'][0].get('finishReason')}")
            elif name in ("Validate answer", "Validate retry"):
                note = "; ".join(("passed" if j["ok"] else "failed: " + "; ".join(j["errors"]))
                                 + f" (attempt {j['attempt']}, {j['checkedFacts']} fact ids, {j['checkedNames']} names)"
                                 for j in out)
            elif name in ("Create issue", "Comment: still firing", "Comment: resolved", "Close issue"):
                note = "; ".join(f"#{j.get('number', j.get('issue_url', '').rsplit('/', 1)[-1])}"
                                 f" {j.get('state', '')}".strip() for j in out)
            started = datetime.fromtimestamp(runs[0]["startTime"] / 1000, UTC).strftime("%H:%M:%S.%f")[:-3]
            print(f"  {started} {name:<22} {runs[0]['executionTime']:>5} ms "
                  f"{len(out):>2} item(s)" + (f"  ERROR {error}" if error else "") + (f"  {note}" if note else ""))
        print()


def dump_issues() -> None:
    for i in sorted(issues(), key=lambda i: i["number"]):
        print("=" * 78)
        print(f"#{i['number']} [{i['state']}] {i['title']}")
        print(f"labels: {', '.join(lbl['name'] for lbl in i['labels'])}")
        print(f"created {i['created_at']}, closed {i['closed_at']}, comments {i['comments']}")
        print("-" * 78)
        print(i["body"])
        for c in gitea(f"/repos/{i['repository']['full_name']}/issues/{i['number']}/comments"):
            print("-" * 30 + f" comment {c['created_at']} by {c['user']['login']}")
            print(c["body"])
    print("=" * 78)


def gemini() -> None:
    n8n = N8n()
    calls = 0
    for summary in sorted(n8n.executions(100), key=lambda e: int(e["id"])):
        _, run_data = describe(n8n, summary["id"])
        for r in run_data.get("Ask Gemini", []) + run_data.get("Ask Gemini again", []):
            for j in items(r):
                calls += 1
                ok = "error" not in j
                print(f"execution {summary['id']} {summary['startedAt']}: "
                      + ("ok, " + str(j.get("usageMetadata", {}).get("totalTokenCount")) + " tokens" if ok
                         else f"error {j['error'].get('message')}"))
    print(f"requests to Gemini recorded in the kept executions: {calls}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "executions"
    if mode == "executions":
        executions(int(sys.argv[2]) if len(sys.argv) > 2 else 30)
    elif mode == "issues":
        dump_issues()
    elif mode == "gemini":
        gemini()
    else:
        raise SystemExit(__doc__)
