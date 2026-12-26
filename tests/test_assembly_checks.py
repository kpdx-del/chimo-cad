"""Independent dimensions from the four-belt example and SKF KMF catalogue."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gearbox_library as g


def case():
    obj = g.pl.load_catalog(ROOT / "examples/gearbox-course.json")
    obj["assembly"] = g.pl.load_catalog(ROOT / "examples/gearbox-routes.json")
    return obj


def candidate(obj):
    # Only change the interfaces under test. This is not a manufacturing BOM.
    rows = {row["id"]: row for row in obj["parts"]}
    for route, name, nut, index, segments in zip(
            obj["assembly"], ["KMF 8", "KMF 12"], [[40, 58, 11], [60, 80, 12]],
            [1, 5], [[[44, 35], [18, 40]], [[20, 60], [28, 55]]]):
        row = rows[route["stack"]]
        rows[route["retention"]]["p"].update(locking="integral", method=name, review="复核压环和止动螺钉")
        route["stack"] = row["id"] = name
        row["p"].update(locking="integral", nut=nut)
        del row["p"]["washer"]
        rows[route["shaft"]]["p"]["segments"][index:index+1] = segments
        for phase in ("install", "remove"):
            route[phase]["steps"].remove("垫圈")
    return obj


class AssemblyTests(unittest.TestCase):
    def setUp(self):
        self.obj = case()

    def issues(self, code):
        return [i for i in g.check(self.obj)["assembly"]["issues"] if i["code"] == code]

    def test_original_fails_both_ways(self):
        before = copy.deepcopy(self.obj)
        report = g.check(self.obj)
        self.assertEqual(self.obj, before)
        self.assertEqual(report["status"], "course_blocked")
        failures = [(i["part"], i["location"]) for i in self.issues("PASSAGE")]
        self.assertCountEqual(failures, [
            ("KM7+MB7", "装入 left -74…-30 mm"), ("KM7+MB7", "拆出 left -74…-30 mm"),
            ("KM11+MB11", "装入 right 307…335 mm"), ("KM11+MB11", "拆出 right 307…335 mm")])
        routes = report["assembly"]["routes"]
        self.assertEqual(routes["KM7+MB7"]["basic_minor"], 33.376)
        self.assertEqual(routes["KM11+MB11"]["basic_minor"], 52.835)

    def test_candidate_still_needs_review(self):
        report = g.check(candidate(self.obj))
        self.assertEqual(report["status"], "course_review")
        self.assertFalse(report["formal_available"])
        r = report["assembly"]["routes"]
        self.assertEqual(r["KMF 8"]["nominal_nut_margin"], 3.376)
        self.assertEqual(r["KMF 12"]["nominal_nut_margin"], 2.835)
        self.assertEqual({i["code"] for i in report["assembly"]["issues"]}, {"LIMITS", "TOOL_UNKNOWN"})

    def test_old_format_never_guesses_routes(self):
        del self.obj["assembly"]
        self.assertEqual(len(self.issues("PATH_MISSING")), 2)
        self.assertEqual(g.check(self.obj)["count"], 47)

    def test_omitted_pitch_or_unknown_source(self):
        del self.obj["assembly"][0]["pitch"]
        del self.obj["assembly"][1]["source"]
        self.assertTrue(self.issues("PATH_INCOMPLETE"))
        self.assertTrue(self.issues("SOURCE_MISSING"))

    def test_no_shaft_edit_detected(self):
        old = copy.deepcopy(self.obj)
        candidate(self.obj)
        for a, b in zip(old["parts"], self.obj["parts"]):
            if b["category"] == "shaft_step":
                b["p"] = a["p"]
        self.assertEqual(len(self.issues("PROFILE_MISMATCH")), 2)

    def test_largest_obstacle_can_be_before_seal(self):
        candidate(self.obj)
        shaft = next(r["p"] for r in self.obj["parts"] if r["id"] == "高速齿轮轴")
        shaft["segments"][0][1] = 39
        self.assertIn("-120…-74", self.issues("PASSAGE")[0]["location"])

    def test_washer_tab_can_block_even_when_nut_passes(self):
        candidate(self.obj)
        p = self.obj["parts"][0]["p"]
        p.update(locking="washer", washer=[40, 58, 1])
        for phase in ("install", "remove"):
            plan = self.obj["assembly"][0][phase]
            steps = plan["steps"]
            steps.insert(steps.index("螺母") if phase=="install" else steps.index("压环"), "垫圈")
            plan["washer_pass"] = 35 if phase == "install" else 36
        self.assertEqual([i["location"] for i in self.issues("PASSAGE")], ["装入 left -74…-30 mm"])

    def test_bad_order_and_removal_tools(self):
        left, right = candidate(self.obj)["assembly"]
        left["install"]["steps"].reverse()
        right["remove"]["steps"].remove("防松")
        right["remove"]["tools"] = {"示例拉爪": [3, 4]}
        left["install"]["passages"] = {"隔套": [40, 40]}
        self.assertEqual({i["location"] for i in self.issues("ORDER")}, {"装入", "拆出"})
        self.assertEqual(self.issues("TOOL_SPACE")[0]["location"], "拆出")
        self.assertEqual(self.issues("PART_PASSAGE")[0]["location"], "装入")

    def test_no_unverified_removal(self):
        del candidate(self.obj)["assembly"][1]["remove"]
        self.assertEqual(self.issues("SEQUENCE_MISSING")[0]["location"], "拆出")

    def test_plate_contact_precedes_seating(self):
        candidate(self.obj)
        self.obj["plates"] = [dict(location="Ⅰ右", stickout=1.5, source="反例", relief=0)]
        self.assertTrue(self.issues("PLATE_BOTTOMS"))
        self.obj["plates"][0]["relief"] = 1.5
        self.assertTrue(self.issues("PLATE_BOTTOMS"))
        del self.obj["plates"][0]["relief"]
        self.assertTrue(self.issues("PLATE_REVIEW"))
        self.obj["plates"][0]["relief"] = 2
        self.assertFalse(self.issues("PLATE_BOTTOMS"))

    def test_ambiguous_or_invalid_input(self):
        for key, value in [("pitch", True), ("pitch", 0), ("pitch", float("nan")),
                           ("entry", "top"), ("seal", "6308"), ("install", [1])]:
            obj = case()
            obj["assembly"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                g.check(obj)
        self.obj["assembly"].append(self.obj["assembly"][0])
        with self.assertRaises(ValueError):
            g.check(self.obj)

    def test_integral_and_washer_conflict(self):
        self.obj["parts"][0]["p"]["locking"] = "integral"
        with self.assertRaises(ValueError):
            g.check(self.obj)

    def test_missing_pitch_still_checks_tab(self):
        route = self.obj["assembly"][0]
        del route["pitch"]
        route["install"]["washer_pass"] = 32.5
        self.assertIn("KM7+MB7", [i["part"] for i in self.issues("PASSAGE")])

    def test_no_steps_still_checks_tools(self):
        r = candidate(self.obj)["assembly"][0]
        r["remove"] = {"tools": {"拉爪": [3, 4]}}
        self.assertTrue(self.issues("TOOL_SPACE"))

    def test_wrong_journal_in_shaft(self):
        candidate(self.obj)
        shaft = next(r["p"] for r in self.obj["parts"] if r["id"] == "高速齿轮轴")
        shaft["segments"][3][1] = 65
        self.assertIn("轴承轴颈", [i["location"] for i in self.issues("PROFILE_MISMATCH")])

    def test_stale_steps_and_retention(self):
        candidate(self.obj)["assembly"][0]["install"]["steps"].insert(2, "垫圈")
        item = next(r["p"] for r in self.obj["parts"] if r["id"] == "高速左")
        item["locking"] = "washer"
        self.assertTrue(self.issues("LOCKING_CONFLICT"))
        self.assertTrue(self.issues("STALE_WASHER"))

    def test_ring_crosses_relief_on_both_ends(self):
        rows = {r["id"]: r["p"] for r in candidate(self.obj)["parts"]}
        left, right = rows["KMF 8"], rows["KMF 12"]
        left.update(end=16, journal_end=12, limit=34, ring=[40, 50, 6], bore_delta=[.1, .15])
        right.update(end=22, journal_end=17, limit=41, ring=[60, 76, 8], bore_delta=[.1, .15])
        rows["高速油封"].update(track=[-74, -34], thread=[-34, -16])
        rows["低速油封"].update(track=[311, 335], thread=[292, 311])
        segments = rows["高速齿轮轴"]["segments"]
        segments[1:3] = [[40, 35], [18, 40], [4, 37]]
        rows["低速轴"]["segments"][5:7] = [[5, 56], [19, 60], [24, 55]]
        result = g.check(self.obj)["assembly"]
        self.assertEqual(result["status"], "review")
        for name in ("KMF 8", "KMF 12"):
            self.assertEqual(result["routes"][name]["ring_overrun"], 1.5)
        left["journal_end"] = 10
        self.assertTrue(self.issues("RELIEF_POSITION"))
        left["journal_end"] = 12
        segments[3][1] = 44
        self.assertTrue(self.issues("RELIEF_PROFILE"))
        segments[3][1] = 37
        right["bore_delta"] = [.15, .1]
        with self.assertRaises(ValueError):
            g.check(self.obj)
        right["bore_delta"] = [.1, .15]
        right["ring"][2] = 6.5
        with self.assertRaises(ValueError):
            g.check(self.obj)

    def test_cli_preserves_report_on_rejection(self):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "scripts/gearbox_library.py", "check",
             "examples/gearbox-course.json", "examples/gearbox-routes.json"],
            cwd=ROOT, capture_output=True, encoding="utf8", timeout=20)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["assembly"]["status"], "blocked")
