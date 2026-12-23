"""Synthetic fixtures: no airport identifiers or facts from the ZSNJ examination."""
def draft(source_id, prefix="SYN", a=None, b=None):
    a=a or {"lat":47.833333333,"lon":123.666666667,"datum":"WGS84","origin":"synthetic"}
    b=b or {"lat":47.333333333,"lon":123.866666667,"datum":"WGS84","origin":"synthetic"}
    return {
        "schema_version":"1.0","id":prefix+"_IAP","airport_id":"SYN_AIRPORT","source_id":source_id,
        "effective_date":None,"purpose":"synthetic_study","magnetic_variation_deg_east":None,
        "evidence":[{"id":"E1","page":1,"bbox":[0,0,1,1],"basis":"synthetic","description":"Explicitly synthetic input; not an aeronautical publication"}],
        "fixes":[{"id":prefix+"_ENTRY","roles":["IAF"],"fly_type":"fly_by","coordinate":a,"evidence":["E1"]},
                 {"id":prefix+"_FINAL","roles":["FAF"],"fly_type":"fly_by","coordinate":b,"evidence":["E1"]}],
        "legs":[{"id":"L1","from_fix":prefix+"_ENTRY","to_fix":prefix+"_FINAL","path_terminator":"TF","encoding_basis":"synthetic","course":None,"distance":None,"turn":"none","evidence":["E1"]}],
        "routes":[{"id":"NORMAL","phase":"approach","leg_ids":["L1"],"evidence":["E1"]}],
        "constraints":[{"id":"A1","fix_id":prefix+"_ENTRY","kind":"altitude","relation":"AT_OR_ABOVE","lower":{"value":1000,"unit":"m"},"upper":None,"reference":"MSL","evidence":["E1"]}],
        "operational_notes":[],"unresolved":[]}
