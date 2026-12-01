"""
Fills in what the app needs in a database whose places are Location nodes
(type 'SeaPort' or 'Airfield'), such as testdb:

  1. The sea network: SeaNode and Passage nodes, SEA_SEGMENT between sea nodes,
     and SEA_ACCESS starting at the SeaPort Locations (Location.id = WPI port id).
  2. The Airfield Locations missing from nodes/airfields.csv. An airfield already
     there, matched by its airfield_id, ICAO or GPS code as Location.id or
     Location.code, is never added a second time.

The rows are read from neo4j-datamodel/ here and sent with the query, so nothing
has to be copied into Neo4j's import folder. Everything is MERGE: running it
again changes nothing. It never deletes or changes an existing Location.

    python load_locations.py --dry-run    # what it would do; writes nothing
    python load_locations.py              # do it, then check the counts

Connection: NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, NEO4J_DATABASE (see neo4j_source.py).
"""
import csv
import os
import sys

import neo4j_source

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "neo4j-datamodel")
BATCH = 1000

SCHEMA = [
    "CREATE CONSTRAINT sea_node_id IF NOT EXISTS FOR (n:SeaNode) REQUIRE n.sea_node_id IS UNIQUE",
    "CREATE CONSTRAINT passage_id IF NOT EXISTS FOR (n:Passage) REQUIRE n.passage_id IS UNIQUE",
    "CREATE INDEX location_id IF NOT EXISTS FOR (n:Location) ON (n.id)",
    "CREATE INDEX sea_segment_id IF NOT EXISTS FOR ()-[r:SEA_SEGMENT]-() ON (r.segment_id)",
    "CREATE INDEX sea_access_segment IF NOT EXISTS FOR ()-[r:SEA_ACCESS]-() ON (r.segment_id)",
]

_LINK_SET = ("SET r.length_nm = toFloat(row.length_nm), r.passage = row.passage, "
             "r.tag_method = row.tag_method, r.geometry_wkt = row.geometry_wkt")
# (file, query): each query gets its rows as $rows. Same properties as load.cypher.
SEA_STEPS = [
    ("nodes/sea_nodes.csv",
     "UNWIND $rows AS row MERGE (s:SeaNode {sea_node_id: row.sea_node_id}) "
     "SET s.lon = toFloat(row.lon), s.lat = toFloat(row.lat), "
     "s.location = point({longitude: toFloat(row.lon), latitude: toFloat(row.lat)})"),
    ("nodes/passages.csv",
     "UNWIND $rows AS row MERGE (x:Passage {passage_id: row.passage_id}) "
     "SET x.name = row.name, x.kind = row.kind, x.tag_method = row.tag_method, "
     "x.max_draft_m = toFloat(row.max_draft_m), x.bbox = row.bbox, x.segment_count = toInteger(row.segment_count)"),
    ("relationships/sea_segments.csv",
     "UNWIND $rows AS row "
     "MATCH (a:SeaNode {sea_node_id: row.from_sea_node_id}), (b:SeaNode {sea_node_id: row.to_sea_node_id}) "
     "MERGE (a)-[r:SEA_SEGMENT {segment_id: row.segment_id}]->(b) " + _LINK_SET),
    ("relationships/port_to_sea_node.csv",
     "UNWIND $rows AS row "
     "MATCH (p:Location {type: 'SeaPort', id: row.port_id}), (s:SeaNode {sea_node_id: row.sea_node_id}) "
     "MERGE (p)-[r:SEA_ACCESS {segment_id: row.segment_id}]->(s) " + _LINK_SET),
    ("relationships/port_to_port.csv",
     "UNWIND $rows AS row "
     "MATCH (a:Location {type: 'SeaPort', id: row.from_port_id}), (b:Location {type: 'SeaPort', id: row.to_port_id}) "
     "MERGE (a)-[r:SEA_ACCESS {segment_id: row.segment_id}]->(b) " + _LINK_SET),
]

EXISTING_AIRFIELDS = "MATCH (l:Location {type: 'Airfield'}) RETURN l.id AS id, l.code AS code, l.country AS country"
NEW_AIRFIELDS = ("UNWIND $rows AS row MERGE (l:Location {type: 'Airfield', id: row.id}) "
                 "ON CREATE SET l.code = row.code, l.name = row.name, l.country = row.country, "
                 "l.lat = row.lat, l.lon = row.lon, l.location = point({srid: 4326, x: row.lon, y: row.lat})")

COUNTS = ("MATCH (n) UNWIND labels(n) AS l "
          "WITH CASE WHEN l = 'Location' THEN 'Location:' + coalesce(n.type, '?') ELSE l END AS label "
          "RETURN label, count(*) AS n")
TYPE_COUNTS = "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n"


def read(name):
    with open(os.path.join(DATA, name), newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _keys(r):
    """Every value an existing Location may use for this airfield as its id or code."""
    return {v for v in (r["airfield_id"], r["icao_code"], r["gps_code"]) if v}


def missing_airfields(csv_rows, existing):
    """The rows of airfields.csv with no Airfield Location yet, as new Location
    properties. `existing`: rows of EXISTING_AIRFIELDS. Country: the existing
    Locations show how a country is written (a name, or the CSV's code); a
    country code no existing airfield shows stays as the code."""
    taken = {str(v) for e in existing for v in (e.get("id"), e.get("code")) if v}
    by_key = {str(v): e for e in existing for v in (e.get("id"), e.get("code")) if v}
    country = {}                  # country_code -> the form the existing Locations use
    for r in csv_rows:
        hit = next((by_key[k] for k in _keys(r) if k in by_key), None)
        if hit is not None and hit.get("country"):
            country.setdefault(r["country_code"], hit["country"])
    out = []
    for r in csv_rows:
        if _keys(r) & taken:
            continue
        out.append({"id": r["airfield_id"], "code": r["icao_code"] or r["gps_code"] or r["airfield_id"],
                    "name": r["name"], "country": country.get(r["country_code"], r["country_code"]),
                    "lat": float(r["lat"]), "lon": float(r["lon"])})
    return out


def connect():
    cfg = neo4j_source.settings()
    try:
        from neo4j import GraphDatabase
    except ImportError:
        sys.exit("The Neo4j Python driver isn't installed. Run:  pip install neo4j")
    if not cfg["password"]:
        sys.exit("NEO4J_PASSWORD is not set (see neo4j_source.py).")
    driver = GraphDatabase.driver(cfg["uri"], auth=(cfg["user"], cfg["password"]))
    driver.verify_connectivity()
    return driver, cfg


def main(argv):
    dry = "--dry-run" in argv
    driver, cfg = connect()
    print("Neo4j at %s, database %s%s" % (cfg["uri"], cfg["database"], " (dry run: nothing is written)" if dry else ""))
    with driver.session(database=cfg["database"]) as s:
        def run(query, **params):
            return s.run(query, **params).data()

        before = {r["label"]: r["n"] for r in run(COUNTS)}
        print("Now: %d SeaPort and %d Airfield Locations, %d SeaNode, %d Passage" % (
            before.get("Location:SeaPort", 0), before.get("Location:Airfield", 0),
            before.get("SeaNode", 0), before.get("Passage", 0)))

        # 1. the sea network
        if not dry:
            for q in SCHEMA:
                try:
                    run(q)
                except Exception as e:     # e.g. a constraint already covers that index: fine
                    print("  (schema: %s)" % str(e).splitlines()[0])
        for name, query in SEA_STEPS:
            rows = read(name)
            if not dry:
                for i in range(0, len(rows), BATCH):
                    run(query, rows=rows[i:i + BATCH])
            print("  %s %s rows from %s" % ("would load" if dry else "loaded", len(rows), name))

        # 2. the missing Airfield Locations
        new = missing_airfields(read("nodes/airfields.csv"), run(EXISTING_AIRFIELDS))
        print("  %s %d Airfield Locations missing from airfields.csv%s" % (
            "would add" if dry else "added", len(new),
            (": " + ", ".join("%s (%s)" % (a["name"], a["id"]) for a in new[:5]) + (" ..." if len(new) > 5 else ""))
            if new else ""))
        if not dry and new:
            for i in range(0, len(new), BATCH):
                run(NEW_AIRFIELDS, rows=new[i:i + BATCH])

        after = {r["label"]: r["n"] for r in run(COUNTS)}
        types = {r["type"]: r["n"] for r in run(TYPE_COUNTS)}
    driver.close()

    want = {"Location:SeaPort": len(read("nodes/ports.csv")), "Location:Airfield": len(read("nodes/airfields.csv")),
            "SeaNode": len(read("nodes/sea_nodes.csv")), "Passage": len(read("nodes/passages.csv")),
            "SEA_SEGMENT": len(read("relationships/sea_segments.csv")),
            "SEA_ACCESS": len(read("relationships/port_to_sea_node.csv")) + len(read("relationships/port_to_port.csv"))}
    have = dict(after, **types)
    print("\n%-20s %8s %8s" % ("", "Neo4j", "expected"))
    bad = 0
    for k, n in want.items():
        ok = have.get(k, 0) == n
        bad += not ok
        print("%-20s %8d %8d  %s" % (k, have.get(k, 0), n, "ok" if ok else "DIFFERENT"))
    print("%-20s %8d %8s  %s" % ("AIRWAY", types.get("AIRWAY", 0), "", "needed for air routes" if not types.get("AIRWAY") else "ok"))
    if dry:
        print("\nDry run: nothing was written. Run without --dry-run to load.")
        return 0
    print("\nAll counts match. Start the server: python server.py" if not bad else
          "\n%d count(s) differ; python neo4j_source.py lists the details." % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
