"""Require the expected database, the API process and a matching backend socket."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import serving_route as route


class ServingRoute(unittest.TestCase):
    def test_placement_refuses_wrong_service_database_and_ambiguous_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "api.env"
            valid = ("LAPLACE_APP_DB='Host=localhost;Database=laplace-app'\n"
                     "LAPLACE_DB=Host=192.0.2.1;Database=laplace;SSL Mode=Require\n")
            config.write_text(valid)
            self.assertEqual(route.placement(config, "192.0.2.1")[1], ("192.0.2.1", 5432, "laplace"))
            for invalid in (valid.replace(".1;", ".2;"), valid.replace("laplace;", "laplace-mono;"),
                            valid.replace("localhost", "192.0.2.1"), valid + valid,
                            valid.replace("Database=laplace;", "Host=another;Database=laplace;")):
                config.write_text(invalid)
                with self.assertRaises(ValueError):
                    route.placement(config, "192.0.2.1")

    def test_others_connections_do_not_prove_api_placement(self):
        line = 'ESTAB 0 0 [::ffff:192.0.2.2]:31224 [::ffff:192.0.2.1]:5432 users:(("dotnet",pid=1234,fd=5))'
        self.assertEqual(route.peers(line, 1234, ("192.0.2.1", 5432)), [("192.0.2.2", 31224)])
        for pid, port in ((123, 5432), (1234, 5433)):
            with self.assertRaises(ValueError):
                route.peers(line, pid, ("192.0.2.1", port))

    def test_requires_both_ends_of_the_same_session(self):
        p = dict(fallback="server", sockets=[["192.0.2.2", 31224]], port=5432, psql=["psql"])
        db = dict(database="laplace", tier0="ab" * 32, version="180006", port="5432", clients=p["sockets"])
        with patch.object(route.socket, "gethostname", return_value="server"), patch.object(route, "run") as sql:
            sql.return_value = json.dumps(db)
            self.assertTrue(route.database(p)["matched_session"])
            for clients in (None, [["192.0.2.2", 31225]], [["192.0.2.3", 31224]]):
                sql.return_value = json.dumps(dict(db, clients=clients))
                with self.assertRaises(ValueError):
                    route.database(p)


if __name__ == "__main__":
    unittest.main()
