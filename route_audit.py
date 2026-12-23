"""Compare actual directed paths (including all branches) with chart itineraries."""
from collections import Counter
from procedures import geometry


def check_paths(network, expected):
    """Expected items: {name, fix_ids, runway_id}. Only auxiliary TF splits may be removed."""
    fixes = {f["id"]:f for f in network["fixes"]}
    legs = {l["id"]:l for l in network["legs"]}
    entries = network["entry_leg_ids"]
    if not expected or len({r["name"] for r in expected}) != len(expected):
        raise ValueError("Supply uniquely named routes")
    if len(fixes) != len(network["fixes"]) or len(legs) != len(network["legs"]):
        raise ValueError("Duplicate identifiers")
    if not entries or len(set(entries)) != len(entries):
        raise ValueError("Entry legs must be nonempty and unique")
    for lid, leg in legs.items():
        if len(leg["fix_ids"]) < 2:
            raise ValueError(f"Bad or too short chain {lid}")
    paths, used, solid, dashed = [], set(), {}, set()
    for lid, leg in legs.items():
        ids = leg["fix_ids"]
        if len(ids) < 2 or set(ids)-fixes.keys() or len(set(ids)) != len(ids):
            raise ValueError(f"Bad or too short chain {lid}")
        for a,b in zip(ids,ids[1:]):
            if (a,b) in solid or (b,a) in solid:
                raise ValueError(f"Repeated physical solid segment {a}/{b}")
            solid[a,b] = lid
        if bool(leg["runway_id"]) == bool(leg["successors"]):
            raise ValueError(f"Invalid Final or dangling chain {lid}")
        for s in leg["successors"]:
            if s["leg_id"] not in legs:
                raise ValueError("Missing successor")
            dashed.add((ids[-1],legs[s["leg_id"]]["fix_ids"][0]))
    for a,b in dashed | set(solid):
        if geometry(fixes[a]["location"],fixes[b]["location"])[0] < .000001:
            raise ValueError(f"Zero-length segment {a}/{b}")
        if (a,b) in dashed and ((a,b) in solid or (b,a) in solid):
            raise ValueError(f"Conflicting solid / dashed roles {a}/{b}")

    pending = [(e,[],[]) for e in entries]
    while pending:
        lid, trace, seq = pending.pop()
        if lid in trace or lid not in legs:
            raise ValueError("Unexpected cycle or missing entry")
        if len(trace) > 500 or len(paths)+len(pending) > 5000:
            raise ValueError("Too many paths for a review")
        leg = legs[lid]
        used.add(lid)
        trace = trace+[lid]
        seq = seq+leg["fix_ids"]
        if leg["runway_id"]:
            if len(seq) != len(set(seq)):
                raise ValueError(f"Repeated fix across approach legs: {trace}")
            for i,k in enumerate(seq):
                if fixes[k]["role"] != "auxiliary":
                    continue
                if i == 0 or i == len(seq)-1:
                    raise ValueError("Cannot hide a missing initial or final fix with an auxiliary point")
                a,mid,b = [fixes[x]["location"] for x in seq[i-1:i+2]]
                # Check the along-track location as well as the IDs. Great-circle interpolation.
                ab, brg = geometry(a,b)
                am, heading = geometry(a,mid)
                import math
                if am >= ab or abs(math.sin(math.radians(heading-brg))*am*1852) > 2 or abs((heading-brg+180)%360-180)>90:
                    raise ValueError(f"Off-track auxiliary point {k}")
            paths.append(dict(leg_ids=trace, runway_id=leg["runway_id"],
                              fix_ids=[k for k in seq if fixes[k]["role"]!="auxiliary"]))
        else:
            pending.extend((s["leg_id"],trace,seq) for s in leg["successors"])
    if used != set(legs):
        raise ValueError("Unreachable legs: "+str(sorted(set(legs)-used)))
    key = lambda p:(p["runway_id"],tuple(p["fix_ids"]))
    want, actual = Counter(map(key,expected)), Counter(map(key,paths))
    labels = {key(p):p["name"] for p in expected}
    if len(labels) != len(expected):
        raise ValueError("Indistinguishable expected routes: compare one name per runway and fix sequence")
    for p in paths:
        p["name"] = labels.get(key(p))
    return dict(passed=want==actual, paths=paths, missing=list((want-actual).elements()),
                unexpected=list((actual-want).elements()), solid_count=len(solid), dashed_count=len(dashed),
                scope="Structural routes including inactive/conditional branches; does not prove ATC selection or flight performance.")
