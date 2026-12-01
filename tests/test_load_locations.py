"""
Checks load_locations.py without a Neo4j server: which airfields it adds, and
that every query gets rows with the columns it uses.

    python -m unittest tests.test_load_locations
"""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import load_locations as L  # noqa: E402


class MissingAirfields(unittest.TestCase):
    def setUp(self):
        self.rows = L.read("nodes/airfields.csv")

    def existing(self, id_is="icao", country=lambda r: "Name of " + r["country_code"]):
        """Airfield Locations as testdb likely holds them: one per airfield with an ICAO code."""
        out = []
        for r in self.rows:
            if r["icao_code"]:
                out.append({"id": r["icao_code"] if id_is == "icao" else r["airfield_id"],
                            "code": r["icao_code"], "country": country(r)})
        return out

    def test_adds_exactly_the_airfields_without_a_location(self):
        for id_is in ("icao", "airfield_id"):
            with self.subTest(id_is=id_is):
                new = L.missing_airfields(self.rows, self.existing(id_is))
                self.assertEqual(len(new), 168)
                self.assertEqual(len(new) + len(self.existing(id_is)), 2285)
                no_icao = {r["airfield_id"] for r in self.rows if not r["icao_code"]}
                self.assertEqual({a["id"] for a in new}, no_icao)

    def test_nothing_twice(self):
        everything = self.existing() + L.missing_airfields(self.rows, self.existing())
        self.assertEqual(L.missing_airfields(self.rows, everything), [])

    def test_new_locations_look_like_the_others(self):
        new = L.missing_airfields(self.rows, self.existing())
        for a in new:
            self.assertEqual(set(a), {"id", "code", "name", "country", "lat", "lon"})
            self.assertTrue(a["code"] and a["name"])
            self.assertIsInstance(a["lat"], float)
        seen = {r["country_code"] for r in self.rows if r["icao_code"]}
        for a, r in ((a, next(r for r in self.rows if r["airfield_id"] == a["id"])) for a in new):
            want = "Name of " + r["country_code"] if r["country_code"] in seen else r["country_code"]
            self.assertEqual(a["country"], want)        # written the way the existing Locations write it

    def test_empty_database_gets_every_airfield(self):
        self.assertEqual(len(L.missing_airfields(self.rows, [])), 2285)


class Queries(unittest.TestCase):
    def test_every_column_a_query_uses_is_in_its_file(self):
        for name, query in L.SEA_STEPS:
            columns = set(L.read(name)[0])
            for col in re.findall(r"row\.(\w+)", query):
                self.assertIn(col, columns, "%s: row.%s" % (name, col))

    def test_sea_access_starts_at_seaport_locations(self):
        for name, query in L.SEA_STEPS:
            if "SEA_ACCESS" in query:
                self.assertIn("(p:Location {type: 'SeaPort', id: row.port_id})"
                              if "port_id" in L.read(name)[0] else
                              "(a:Location {type: 'SeaPort', id: row.from_port_id})", query)

    def test_only_merge_never_delete(self):
        for q in [q for _, q in L.SEA_STEPS] + [L.NEW_AIRFIELDS]:
            self.assertNotIn("CREATE (", q)
            self.assertNotIn("DELETE", q.upper())
            self.assertIn("MERGE", q)


if __name__ == "__main__":
    unittest.main()
