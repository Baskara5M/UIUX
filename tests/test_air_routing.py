"""
Checks the air side without a Neo4j server: the airfield and airway loaders in
neo4j_source.py, the air graph sea_routing.SeaGraph.load_air() builds from them
(server.py's AIR), and server.py's POST /api/route.

A stand-in answers the two air queries the way Neo4j would: rows in a random
order, empty values as null, numbers as numbers. The airfields come from
nodes/airfields.csv. The airways come from nodes/awy.csv, the sample around
Hawaii, with the waypoint's name as its waypoint_id. The app itself never reads
these files; only this stand-in does.

    python -m unittest tests.test_air_routing
"""
import csv
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import neo4j_source  # noqa: E402
from neo4j_source import SourceError  # noqa: E402
from sea_routing import ACCESS_NM, DenialArea, SeaGraph, great_circle_nm  # noqa: E402
from validate_data import DataError  # noqa: E402

CSV = os.path.join(ROOT, "neo4j-datamodel", "nodes", "airfields.csv")
WP = SeaGraph.WAYPOINT


def neo4j_rows():
    """What Neo4j returns for AIRFIELD_QUERY (Location nodes with type 'Airfield'),
    built from airfields.csv: Location.id is the airfield_id, Location.code its ICAO code."""
    with open(CSV, encoding="utf-8") as f:
        rows = [{"id": r["airfield_id"], "code": r["icao_code"] or None,
                 "name": r["name"] or None, "country": r["country_code"] or None, "type": "Airfield",
                 "lat": float(r["lat"]), "lon": float(r["lon"])}
                for r in csv.DictReader(f)]
    random.Random(1).shuffle(rows)             # Neo4j promises no order
    return rows


AWY = os.path.join(ROOT, "neo4j-datamodel", "nodes", "awy.csv")


def airway_rows():
    """What Neo4j returns for AIRWAY_QUERY, built from awy.csv."""
    with open(AWY, encoding="utf-8-sig") as f:
        rows = [{"from_id": r["from_name"], "from_name": r["from_name"],
                 "from_lat": float(r["from_lat"]), "from_lon": float(r["from_lon"]),
                 "to_id": r["to_name"], "to_name": r["to_name"], "to_lat": float(r["to_lat"]), "to_lon": float(r["to_lon"]),
                 "segment_id": r["segmenet_id"], "airway": r["airway"], "airway_level": None,
                 "lower_fl": int(r["lower_ft"]), "upper_fl": int(r["upper_ft"]), "distance_nm": None}
                for r in csv.DictReader(f)]
    random.Random(2).shuffle(rows)             # Neo4j promises no order
    return rows


def fake(rows, airways=None):
    def run(query):
        if query == neo4j_source.AIRWAY_QUERY:
            return [dict(r) for r in (airways if airways is not None else airway_rows())]
        assert query == neo4j_source.AIRFIELD_QUERY
        return [dict(r) for r in rows]
    return run


class LoadAirfields(unittest.TestCase):
    def test_every_airfield_once_in_name_order(self):
        rows = neo4j_rows()
        got = neo4j_source.load_airfields(fake(rows))
        self.assertEqual(len(got), len(rows))
        self.assertEqual(len({a["id"] for a in got}), len(rows))
        self.assertEqual(got, sorted(got, key=lambda a: (a["name"], a["id"])))

    def test_fields_are_what_the_page_expects(self):
        by_id = {a["id"]: a for a in neo4j_source.load_airfields(fake(neo4j_rows()))}
        self.assertEqual(by_id["RODN"], {"id": "RODN", "code": "RODN", "name": "Kadena Air Base",
                                         "country": "JP", "type": "Airfield", "lat": 26.351667, "lon": 127.769444})
        for a in by_id.values():                 # a Location with no code shows its id, never None
            self.assertIsInstance(a["code"], str)
            self.assertTrue(a["code"])

    def test_no_code_falls_back_to_the_id(self):
        rows = neo4j_rows()
        rows[0].update(code=None)
        by_id = {a["id"]: a for a in neo4j_source.load_airfields(fake(rows))}
        self.assertEqual(by_id[rows[0]["id"]]["code"], rows[0]["id"])

    def test_queries(self):
        self.assertIn("(a:Location {type: 'Airfield'})", neo4j_source.AIRFIELD_QUERY)
        self.assertTrue(neo4j_source.AIRWAY_QUERY.startswith("MATCH (a:Waypoint)-[r:AIRWAY]->(b:Waypoint) "))

    def test_same_answer_whatever_order_neo4j_uses(self):
        rows = neo4j_rows()
        self.assertEqual(neo4j_source.load_airfields(fake(rows)), neo4j_source.load_airfields(fake(rows[::-1])))

    def test_bad_data_is_refused(self):
        def broken(change):
            rows = neo4j_rows()
            change(rows)
            with self.assertRaises(DataError) as e:
                neo4j_source.load_airfields(fake(rows))
            return str(e.exception)
        self.assertIn("type 'Airfield'", broken(lambda rows: rows.clear()))
        self.assertIn("more than once", broken(lambda rows: rows.extend([dict(r) for r in rows])))
        self.assertIn("not a valid position", broken(lambda rows: rows[0].update(lat=None)))
        self.assertIn("name is blank", broken(lambda rows: rows[0].update(name=None)))

    def test_count_is_not_compared_with_the_build(self):
        rows = neo4j_rows()
        rows.pop()                               # one airfield fewer than airfields.csv: still loads
        self.assertEqual(len(neo4j_source.load_airfields(fake(rows))), len(rows))

    def test_a_failed_query_is_a_source_error(self):
        def run(query):
            raise RuntimeError("connection lost")
        with self.assertRaises(SourceError):
            neo4j_source.load_airfields(run)


@unittest.skipUnless(os.path.isfile(AWY), "the sample airways file, nodes/awy.csv, is not here")
class AirGraph(unittest.TestCase):
    """SeaGraph.load_air(): the airways, searched by the sea code."""

    @classmethod
    def setUpClass(cls):
        cls.g = SeaGraph.load_air(fake(neo4j_rows()))

    def access(self):
        """airfield id -> (waypoint name, nm)"""
        return {e[0]: (e[1][len(WP):], e[2]) for e in self.g.edges.values() if e[4] == "port_access"}

    def test_graph_is_what_the_rows_describe(self):
        rows = airway_rows()
        names = {r["from_name"] for r in rows} | {r["to_name"] for r in rows}
        self.assertEqual({n[len(WP):] for n in self.g.coords if n.startswith(WP)}, names)
        segments = [e for e in self.g.edges.values() if e[4] == "segment"]
        self.assertEqual(len(segments), len(rows))
        self.assertEqual(sum(len(v) for k, v in self.g.adj.items() if k.startswith(WP))
                         - len(self.access()), 2 * len(rows))                  # both ways
        self.assertEqual(set(self.g.passages), {r["airway"] for r in rows})
        self.assertEqual({p["type"] for p in self.g.ports.values()}, {"Airfield"})

    def test_airfields_join_at_their_nearest_waypoint(self):
        access = self.access()
        self.assertEqual(access["PHNL"][0], "HNL")
        self.assertLess(access["PHNL"][1], 1)
        self.assertNotIn("RODN", access)                 # Kadena is nowhere near Hawaii's airways
        waypoints = {n: p for n, p in self.g.coords.items() if n.startswith(WP)}
        for aid, p in ((aid, self.g.coords[aid]) for aid in self.g.ports):
            want = min(((great_circle_nm(p, q), n[len(WP):]) for n, q in waypoints.items()), default=None)
            if want is None or want[0] > ACCESS_NM:      # the grid search finds exactly what brute force does
                self.assertNotIn(aid, access)
            else:
                self.assertEqual(access[aid][0], want[1])
                self.assertAlmostEqual(access[aid][1], want[0], places=9)

    def test_route_phnl_to_phto(self):
        r = self.g.describe(self.g.shortest("PHNL", "PHTO"))
        self.assertEqual(r["length_nm"], 205.1)          # as the old air_routing.AirGraph answered
        self.assertEqual(r["passages"], ["R464", "R578"])
        self.assertEqual(r["line"][0], self.g.coords["PHNL"])
        self.assertEqual(r["line"][-1], self.g.coords["PHTO"])
        direct = great_circle_nm(self.g.coords["PHNL"], self.g.coords["PHTO"])
        self.assertGreaterEqual(r["length_nm"], direct - 1)     # never shorter than the straight line

    def test_same_length_both_ways_and_whatever_order_neo4j_uses(self):
        there = self.g.shortest("PHNL", "PHTO")
        self.assertAlmostEqual(self.g.shortest("PHTO", "PHNL").length_nm, there.length_nm, places=6)
        other = SeaGraph.load_air(fake(neo4j_rows()[::-1], airway_rows()[::-1]))
        self.assertEqual(other.edges, self.g.edges)
        self.assertEqual(other.shortest("PHNL", "PHTO").edges, there.edges)

    def test_k_routes_and_distinct_corridors(self):
        yen = self.g.k_shortest("PHNL", "PHTO", 3)
        self.assertGreaterEqual(len(yen), 2)
        self.assertEqual([r.length_nm for r in yen], sorted(r.length_nm for r in yen))
        self.assertGreaterEqual(len(self.g.distinct_routes("PHNL", "PHTO", 3)), 1)

    def test_airfields_are_never_waypoints(self):
        for r in self.g.k_shortest("PHNL", "PHTO", 3):
            self.assertEqual([n for n in r.nodes if n in self.g.ports], ["PHNL", "PHTO"])

    def test_denial_area_moves_the_route(self):
        best = self.g.describe(self.g.shortest("PHNL", "PHTO"))
        middle = best["line"][len(best["line"]) // 2]
        closed = self.g.links_in_areas([DenialArea({"type": "circle", "center": middle, "radius_nm": 5})])
        self.assertTrue(closed)
        detour = self.g.shortest("PHNL", "PHTO", banned_edges=closed)
        if detour is not None:
            self.assertFalse(closed & set(detour.edges))
            self.assertGreaterEqual(detour.length_nm, best["length_nm"] - 0.1)

    def test_airfield_off_the_airways(self):
        self.assertFalse(self.g.on_network("RODN"))
        self.assertTrue(self.g.on_network("PHNL"))

    def test_bad_airways_are_refused(self):
        def broken(change):
            rows = airway_rows()
            change(rows)
            with self.assertRaises(DataError) as e:
                SeaGraph.load_air(fake(neo4j_rows(), rows))
            return str(e.exception)
        self.assertIn("no AIRWAY relationships", broken(lambda rows: rows.clear()))
        self.assertIn("not a valid position", broken(lambda rows: rows[0].update(to_lat=None)))
        self.assertIn("two different positions", broken(lambda rows: rows[0].update(from_lat=rows[0]["from_lat"] + 1)))


@unittest.skipUnless(os.path.isfile(AWY), "the sample airways file, nodes/awy.csv, is not here")
class Router(unittest.TestCase):
    """server.py's POST /api/route: Location.type picks SEA or AIR."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        import test_neo4j_source
        cls.server = test_neo4j_source.load_server()

    def test_both_graphs_loaded(self):
        s = self.server
        self.assertIsNotNone(s.AIR)
        self.assertIs(s.GRAPHS["SeaPort"], s.SEA)
        self.assertIs(s.GRAPHS["Airfield"], s.AIR)
        self.assertEqual({p["type"] for p in s.LOCATION_LIST}, {"SeaPort", "Airfield"})
        on = {p["id"]: p["on_airways"] for p in s.LOCATION_LIST if p["type"] == "Airfield"}
        self.assertTrue(on["PHNL"])
        self.assertFalse(on["RODN"])

    def test_old_air_page_is_gone(self):
        self.assertNotIn("/air_routing.html", self.server.STATIC)

    def test_two_airfields_route_on_air(self):
        r = self.server.find_route({"from": "PHNL", "to": "PHTO", "k": 2, "method": "yen"})
        self.assertEqual(r["mode"], "air")
        self.assertEqual(r["routes"][0]["length_nm"], 205.1)
        self.assertEqual(r["routes"][0]["passages"], ["R464", "R578"])

    def test_two_seaports_route_on_sea(self):
        sea = [p["id"] for p in self.server.PORT_LIST if p["name"] in ("Busan", "Subic Bay")]
        r = self.server.find_route({"from": sea[0], "to": sea[1], "k": 1})
        self.assertEqual(r["mode"], "sea")
        self.assertEqual(r["routes"][0]["length_nm"],
                         self.server.find_routes({"from": sea[0], "to": sea[1], "k": 1})["routes"][0]["length_nm"])

    def test_mixed_and_unknown_are_refused(self):
        port = self.server.PORT_LIST[0]["id"]
        for body, text in (({"from": port, "to": "PHNL"}, "SeaPort"), ({"from": "NOPE", "to": "PHNL"}, "Unknown"),
                           ({"from": ["x"], "to": "PHNL"}, "location ids"),
                           ({"from": "PHNL", "to": "PHNL"}, "same airfield"),
                           ({"from": "PHNL", "to": "RODN"}, "not on the airway network")):
            with self.assertRaises(self.server.BadRequest) as e:
                self.server.find_route(body)
            self.assertIn(text, str(e.exception))


if __name__ == "__main__":
    unittest.main()
