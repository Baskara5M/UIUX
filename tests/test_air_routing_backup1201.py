"""
Checks the air side (air_routing.py) without a Neo4j server.

A stand-in answers air_routing's two queries the way Neo4j would: rows in a
random order, empty values as null, numbers as numbers. The airfields come
from nodes/airfields.csv. The airways come from nodes/awy.csv, the sample
around Hawaii, with the waypoint's name as its waypoint_id. The app itself
never reads these files; only this stand-in does.

    python -m unittest tests.test_air_routing
"""
import csv
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import air_routing  # noqa: E402
from neo4j_source import SourceError  # noqa: E402
from validate_data import DataError  # noqa: E402

CSV = os.path.join(ROOT, "neo4j-datamodel", "nodes", "airfields.csv")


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
        if query == air_routing.AIRWAY_QUERY:
            return [dict(r) for r in (airways if airways is not None else airway_rows())]
        assert query == air_routing.AIRFIELD_QUERY
        return [dict(r) for r in rows]
    return run


class LoadAirfields(unittest.TestCase):
    def test_every_airfield_once_in_name_order(self):
        rows = neo4j_rows()
        got = air_routing.load_airfields(fake(rows))
        self.assertEqual(len(got), len(rows))
        self.assertEqual(len({a["id"] for a in got}), len(rows))
        self.assertEqual(got, sorted(got, key=lambda a: (a["name"], a["id"])))

    def test_fields_are_what_the_page_expects(self):
        by_id = {a["id"]: a for a in air_routing.load_airfields(fake(neo4j_rows()))}
        self.assertEqual(by_id["RODN"], {"id": "RODN", "code": "RODN", "name": "Kadena Air Base",
                                         "country": "JP", "type": "Airfield", "lat": 26.351667, "lon": 127.769444})
        for a in by_id.values():                 # a Location with no code shows its id, never None
            self.assertIsInstance(a["code"], str)
            self.assertTrue(a["code"])

    def test_no_code_falls_back_to_the_id(self):
        rows = neo4j_rows()
        rows[0].update(code=None)
        by_id = {a["id"]: a for a in air_routing.load_airfields(fake(rows))}
        self.assertEqual(by_id[rows[0]["id"]]["code"], rows[0]["id"])

    def test_query_reads_airfield_locations(self):
        self.assertIn("(a:Location {type: 'Airfield'})", air_routing.AIRFIELD_QUERY)

    def test_same_answer_whatever_order_neo4j_uses(self):
        rows = neo4j_rows()
        again = rows[::-1]
        self.assertEqual(air_routing.load_airfields(fake(rows)), air_routing.load_airfields(fake(again)))

    def test_bad_data_is_refused(self):
        def broken(change):
            rows = neo4j_rows()
            change(rows)
            with self.assertRaises(DataError) as e:
                air_routing.load_airfields(fake(rows))
            return str(e.exception)
        self.assertIn("type 'Airfield'", broken(lambda rows: rows.clear()))
        self.assertIn("more than once", broken(lambda rows: rows.extend([dict(r) for r in rows])))
        self.assertIn("not a valid position", broken(lambda rows: rows[0].update(lat=None)))
        self.assertIn("name is blank", broken(lambda rows: rows[0].update(name=None)))
        self.assertIn("build wrote", broken(lambda rows: rows.pop()))

    def test_a_failed_query_is_a_source_error(self):
        def run(query):
            raise RuntimeError("connection lost")
        with self.assertRaises(SourceError):
            air_routing.load_airfields(run)


@unittest.skipUnless(os.path.isfile(AWY), "the sample airways file, nodes/awy.csv, is not here")
class Airways(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = air_routing.AirGraph.load(fake(neo4j_rows()))

    def test_graph_is_what_the_rows_describe(self):
        rows = airway_rows()
        names = {r["from_name"] for r in rows} | {r["to_name"] for r in rows}
        self.assertEqual(set(self.g.waypoints), names)
        self.assertEqual(len(self.g.segments), len(rows))
        self.assertEqual(sum(len(v) for v in self.g.adj.values()), 2 * len(rows))   # both ways

    def test_airfields_join_at_their_nearest_waypoint(self):
        self.assertEqual(self.g.access["PHNL"][0], "HNL")
        self.assertLess(self.g.access["PHNL"][1], 1)
        self.assertNotIn("RODN", self.g.access)          # Kadena is nowhere near Hawaii's airways
        for wp, nm in self.g.access.values():
            self.assertLessEqual(nm, air_routing.ACCESS_NM)

    def test_route_adds_up_and_joins_end_to_end(self):
        r = self.g.route("PHNL", "PHTO")
        self.assertEqual(r["waypoints"][0]["name"], "HNL")
        self.assertEqual(r["waypoints"][-1]["name"], "ITO")
        self.assertEqual(r["hops"], len(r["legs"]))
        self.assertEqual(len(r["line"]), len(r["waypoints"]) + 2)
        for a, b in zip(r["legs"], r["legs"][1:]):
            self.assertEqual(a["to"], b["from"])
        total = sum(leg["nm"] for leg in r["legs"]) + sum(r["access_nm"])
        self.assertAlmostEqual(r["length_nm"], total, delta=0.1 * (len(r["legs"]) + 2))
        direct = air_routing.great_circle_nm((21.318681, -157.922429), (19.721399, -155.048004))
        self.assertGreaterEqual(r["length_nm"], direct - 1)     # never shorter than the straight line

    def test_same_length_both_ways_and_whatever_order_neo4j_uses(self):
        back = self.g.route("PHTO", "PHNL")
        self.assertEqual(back["length_nm"], self.g.route("PHNL", "PHTO")["length_nm"])
        other = air_routing.AirGraph.load(fake(neo4j_rows()[::-1], airway_rows()[::-1]))
        self.assertEqual(other.route("PHNL", "PHTO"), self.g.route("PHNL", "PHTO"))

    def test_requests_that_cannot_be_routed(self):
        for origin, goal, text in (("PHNL", "PHNL", "same airfield"), ("PHNL", "NOPE", "Unknown destination"),
                                   ("NOPE", "PHNL", "Unknown origin"), ("PHNL", "RODN", "not on the airway network")):
            with self.assertRaises(air_routing.RouteError) as e:
                self.g.route(origin, goal)
            self.assertIn(text, str(e.exception))

    def test_bad_airways_are_refused(self):
        def broken(change):
            rows = airway_rows()
            change(rows)
            with self.assertRaises(DataError) as e:
                air_routing.AirGraph.load(fake(neo4j_rows(), rows))
            return str(e.exception)
        self.assertIn("no AIRWAY relationships", broken(lambda rows: rows.clear()))
        self.assertIn("not a valid position", broken(lambda rows: rows[0].update(to_lat=None)))
        self.assertIn("two different positions", broken(lambda rows: rows[0].update(from_lat=rows[0]["from_lat"] + 1)))


@unittest.skipUnless(os.path.isfile(AWY), "the sample airways file, nodes/awy.csv, is not here")
class AirAsSeaGraph(unittest.TestCase):
    """sea_routing.SeaGraph.from_air: the airways searched by the sea code (server.py's AIR)."""

    @classmethod
    def setUpClass(cls):
        from sea_routing import SeaGraph
        cls.air = air_routing.AirGraph.load(fake(neo4j_rows()))
        cls.g = SeaGraph.from_air(cls.air)

    def test_same_shortest_route_as_airgraph(self):
        want = self.air.route("PHNL", "PHTO")
        got = self.g.describe(self.g.shortest("PHNL", "PHTO"))
        self.assertAlmostEqual(got["length_nm"], want["length_nm"], delta=0.2)
        self.assertEqual(got["passages"], want["airways"])
        self.assertEqual(got["line"][0], (want["line"][0][0], want["line"][0][1]))
        self.assertEqual(got["line"][-1], (want["line"][-1][0], want["line"][-1][1]))

    def test_k_routes_and_distinct_corridors(self):
        yen = self.g.k_shortest("PHNL", "PHTO", 3)
        self.assertGreaterEqual(len(yen), 2)
        self.assertEqual([r.length_nm for r in yen], sorted(r.length_nm for r in yen))
        self.assertGreaterEqual(len(self.g.distinct_routes("PHNL", "PHTO", 3)), 1)

    def test_airfields_are_never_waypoints(self):
        for r in self.g.k_shortest("PHNL", "PHTO", 3):
            self.assertEqual([n for n in r.nodes if n in self.g.ports], ["PHNL", "PHTO"])

    def test_denial_area_moves_the_route(self):
        from sea_routing import DenialArea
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
        types = {p["type"] for p in s.LOCATION_LIST}
        self.assertEqual(types, {"SeaPort", "Airfield"})

    def test_two_airfields_route_on_air(self):
        r = self.server.find_route({"from": "PHNL", "to": "PHTO", "k": 2, "method": "yen"})
        self.assertEqual(r["mode"], "air")
        self.assertTrue(r["routes"])
        self.assertTrue(r["routes"][0]["passages"])          # airway names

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
                           ({"from": "PHNL", "to": "RODN"}, "not on the airway network")):
            with self.assertRaises(self.server.BadRequest) as e:
                self.server.find_route(body)
            self.assertIn(text, str(e.exception))


if __name__ == "__main__":
    unittest.main()
