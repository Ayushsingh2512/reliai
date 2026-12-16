import json, sys
from collections import defaultdict

GT = {  # VERIFY against docs/evaluation plan before using; None = not defined yet
    "S1": ("order-service", "CODE_ERROR"), "S2": None,
    "S3": ("postgresql", "RESOURCE_EXHAUSTION"), "S4": ("postgresql", "RESOURCE_EXHAUSTION"),
    "S5": ("redis", "DEPENDENCY_FAILURE"), "S6": ("user-service", "SERVICE_UNAVAILABLE"),
    "S7": ("user-service", "CASCADING"), "S8": ("order-service", "RESOURCE_EXHAUSTION"),
}
rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip()][1:]
st = defaultdict(lambda: {"n": 0, "blocked": 0, "comp": 0, "typ": 0, "both": 0, "ms": [], "cites": []})
for r in rows:
    s = st[r["mode"]]
    if r["status"] != "completed":
        s["blocked"] += 1
        continue
    truth = GT.get(r["scenario"])
    if truth is None:
        continue
    d = r["diagnosis"]
    c, t = d["affected_component"] == truth[0], d["failure_type"] == truth[1]
    s["n"] += 1; s["comp"] += c; s["typ"] += t; s["both"] += (c and t)
    s["ms"].append(r.get("analysis_duration_ms") or 0); s["cites"].append(len(d.get("citation_ids") or []))
print("mode                 scored blocked component type both  mean_ms mean_cites")
for m, s in sorted(st.items()):
    n = s["n"] or 1
    print(f'{m:<20} {s["n"]:>6} {s["blocked"]:>7} {s["comp"]:>5}/{s["n"]:<3} {s["typ"]:>3}/{s["n"]:<2} {s["both"]:>3}/{s["n"]:<2} {sum(s["ms"])/n:>7.0f} {sum(s["cites"])/n:>10.1f}')