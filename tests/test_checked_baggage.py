import json
import logging
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from core.alerter import Alerter
from core.models import FlightPrice, Route
from core.storage import PriceStorage
from crawlers.tongcheng import TongchengCrawler
from scripts.render_report import render

DATE = "2027-01-15"


def policy(price, flags, kg, kind=0):
    return {"atp": price, "fs": [{"ft": 7, "fcs": flags}],
            "brs": [{"bpt": kind, "al": kg, "cn": -1}]}


def parse(*policies, date=DATE):
    data = {
        "d": "KMG", "a": "WNZ", "dd": date, "lp": 380,
        "fs": [{"ft": 7, "fis": [
            {"fc": "6", "fd": "只看有票"}, {"fc": "48", "fd": "含免费托运行李"},
            {"fc": "11", "fd": "手提行李"}]}],
        "fl": [{"fn": "KN5008", "lps": policies}],
    }
    response = {"text": json.dumps({"data": data})}
    return TongchengCrawler._quotes([response], "KMG", "WNZ", DATE)


class CheckedBaggageTests(unittest.TestCase):
    def test_same_policy_and_filter_group_required(self):
        wrong_group = policy(390, ["6", "48"], 20)
        wrong_group["fs"][0]["ft"] = 99
        quotes = parse(policy(380, ["6", "11"], 10), wrong_group,
                       policy(400, ["6", "48"], 20), policy(420, ["6", "48"], 30))
        self.assertEqual([(p.price, p.checked_kg) for p in quotes], [(380, 0), (400, 20)])
        self.assertEqual(quotes[1].flight_no, "KN5008")

    def test_unknown_unavailable_and_nonadult_are_excluded(self):
        quotes = parse(policy(390, ["6"], 30), policy(390, ["48"], 20),
                       policy(390, ["6", "48"], 0), policy(390, ["6", "48"], None),
                       policy(390, ["6", "48"], 20, kind=1), {"atp": 400})
        self.assertEqual(len(quotes), 1)
        self.assertFalse(quotes[0].checked_kg)
        self.assertEqual(parse(date="2027-01-17"), [])

    def test_alert_state_is_separate(self):
        route = Route("KMG", "昆明", "WNZ", "温州", [DATE], 650)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceStorage(str(Path(tmp) / "prices.db"))
            sender = Mock()
            alerter = Alerter(logging.getLogger(), sender, db)
            for _ in range(2):
                alerter.check_and_alert(route, parse(policy(400, ["6", "48"], 20)))
            self.assertEqual(sender.send.call_count, 2)
            self.assertIn("免费托运 20kg", sender.send.call_args.args[0])
            self.assertIn("KN5008", sender.send.call_args.args[1])
            alerter.check_and_alert(route, parse(policy(680, ["6", "48"], 20)))
            self.assertEqual(sender.send.call_count, 2)

    def test_can_notify_checked_baggage_only(self):
        route = Route("KMG", "昆明", "WNZ", "温州", [DATE], 650)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceStorage(str(Path(tmp) / "prices.db"))
            sender = Mock()
            alerter = Alerter(logging.getLogger(), sender, db, notify_regular=False)
            alerter.check_and_alert(route, parse(policy(380, ["6"], 0),
                                                policy(400, ["6", "48"], 10)))
            self.assertEqual(sender.send.call_count, 1)
            self.assertIn("免费托运 10kg", sender.send.call_args.args[0])

    def test_20kg_upgrade_has_a_separate_alert(self):
        route = Route("KMG", "昆明", "WNZ", "温州", [DATE], 650)
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceStorage(str(Path(tmp) / "prices.db"))
            sender = Mock()
            alerter = Alerter(logging.getLogger(), sender, db, notify_regular=False)
            alerter.check_and_alert(route, parse(policy(400, ["6", "48"], 10)))
            alerter.check_and_alert(route, parse(policy(400, ["6", "48"], 20)))
            self.assertEqual(sender.send.call_count, 2)
            self.assertIn("免费托运 20kg", sender.send.call_args.args[0])

    def test_export_and_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceStorage(str(Path(tmp) / "prices.db"))
            db.save_many(parse(policy(400, ["6", "48"], 20)))
            db.save(FlightPrice("tongcheng", "WNZ", "KMG", "2027-02-20", 450))
            for complete in (False, True):
                if complete:
                    db.save(FlightPrice("tongcheng", "WNZ", "KMG", "2027-02-20",
                                        520, flight_no="DR6592", checked_kg=10))
                script = Path(__file__).resolve().parents[1] / "scripts/export_results.py"
                subprocess.run([sys.executable, str(script), "--db", db.db_path,
                                "--out", "out.json"], cwd=tmp, check=True)
                data = json.loads((Path(tmp) / "out.json").read_text())["data"]
                html = render(data["query"], data["summary"], data["trend"])
                self.assertIn("¥830", html)
                self.assertEqual("¥920" in html, complete)
                self.assertEqual("本轮暂无可核实" in html, not complete)
                self.assertEqual(data["summary"][0]["per_platform"]["tongcheng"], 380)
                self.assertEqual(len(data["trend"][DATE]["tongcheng"]), 1)
