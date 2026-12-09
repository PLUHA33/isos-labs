"""Summary of the Gemini request ledger (.llm-usage/ledger.jsonl, written by every LLM client).

    python scripts/llm_usage.py
"""

import collections
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
LEDGER = pathlib.Path(__file__).resolve().parent.parent / ".llm-usage" / "ledger.jsonl"

rows = [json.loads(line) for line in LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
by = collections.defaultdict(lambda: collections.Counter())
for r in rows:
    c = by[(r["component"], r["kind"])]
    c["requests"] += 1
    for k in ("prompt", "output", "thoughts", "total", "tokens"):
        c[k] += r.get(k) or 0

print(f"ledger {LEDGER.name}: {len(rows)} requests, {rows[0]['at']} .. {rows[-1]['at']} "
      f"(rows without Z are local time, UTC+2), models {sorted({r['model'] for r in rows})}")
print(f"{'component':<16}{'kind':<14}{'requests':>9}{'prompt':>10}{'output':>9}{'thoughts':>9}{'total':>10}")
for (component, kind), c in sorted(by.items()):
    print(f"{component:<16}{kind:<14}{c['requests']:>9}{c['prompt']:>10}{c['output']:>9}"
          f"{c['thoughts']:>9}{c['total'] or c['tokens']:>10}")
generate = [r for r in rows if r["kind"] == "generate"]
print(f"generate_content: {len(generate)} requests, {sum(r['total'] or 0 for r in generate)} tokens; "
      f"count_tokens: {sum(r['kind'] == 'count_tokens' for r in rows)} requests; "
      f"429 answers: {sum(r['kind'] == 'generate_429' for r in rows)}")
