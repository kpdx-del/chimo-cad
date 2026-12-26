"""Independent witness values from the four-belt report, plus synthetic boundary cases."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import gearbox_library
from assembly_space import audit_space, measured_boss


def codes(report):
    return {i["code"] for i in report["issues"]}


class AssemblySpaceTest(unittest.TestCase):
    def setUp(self):
        self.s = json.loads((ROOT / "examples/gearbox-space.json").read_text(encoding="utf-8"))
        self.cap = self.s["covers"][0]

    def test_dxf_actual_edges_overrule_json(self):
        msp = ezdxf.new(units=4).modelspace()
        self.s["covers"] = [self.cap]
        for y in (820, 934):
            msp.add_line((290, y), (252, y))
        r = audit_space(self.s, msp)
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(r["metrics"]["1L"]["outer_wall"], -4)
        self.assertTrue({"BOSS_PCD", "BOSS_BREAKOUT"} <= codes(r))
        for y in (811,943):
            msp.add_lwpolyline([(252, y), (290, y)])
        self.assertIn("BOSS_UNKNOWN", codes(audit_space(self.s, msp)))

    def test_vertical_six_bosses_scan_once_and_refresh_after_edit(self):
        msp = ezdxf.new(units=4).modelspace()
        self.s.pop("view_y")
        self.s.update(probe_axis="y", view_x=[201, 771])
        # Independent A.6 station coordinates, with both directions and closed edges.
        centers = [678, 533, 363, 678, 533, 363]
        diameters = [132, 142, 172, 132, 142, 172]
        for i, row in enumerate(self.s["covers"]):
            a, b = (165, 203) if i < 3 else (483, 445)
            x = centers[i]
            row.update(probe=[a, b, x], measured_od=999)
            u, v = x-diameters[i]/2, x+diameters[i]/2
            msp.add_lwpolyline([(u, a), (v, a), (v, b), (u, b)], close=True)
        with patch.object(msp, "query", wraps=msp.query) as query:
            report = audit_space(self.s, msp)
            query.assert_called_once_with("LINE LWPOLYLINE")
        self.assertEqual([report["metrics"][c["id"]]["measured_od"] for c in self.s["covers"]], diameters)
        self.assertNotIn("BOSS_UNKNOWN", codes(report))
        msp.delete_entity(msp.query("LWPOLYLINE").first)
        changed = audit_space(self.s, msp)
        self.assertIn("BOSS_UNKNOWN", codes(changed))
        self.assertNotIn("measured_od", changed["metrics"]["1L"])

    def test_vertical_probe_rejects_wrong_axis_window_bulge_and_ambiguity(self):
        msp = ezdxf.new(units=4).modelspace()
        p = [203, 165, 678]
        msp.add_line((612, 165), (612, 203))
        msp.add_lwpolyline([(744, 165, 0.2), (744, 203, 0)], format="xyb")
        self.assertIsNone(measured_boss(msp, p, probe_axis="y"))
        msp.add_line((744, 203), (744, 165))
        self.assertEqual(measured_boss(msp, p, 90, probe_axis="y"), 132)
        self.assertIsNone(measured_boss(msp, p))
        for x in (597, 759):
            msp.add_line((x, 165), (x, 203), dxfattribs={"linetype": "CONTINUOUS"})
        self.assertIsNone(measured_boss(msp, p, probe_axis="y"))
        self.assertEqual(measured_boss(msp, p, probe_axis="y", view_x=[610, 750]), 132)
        for settings in ({"probe_axis": "z"}, {"probe_axis": "y"}, {"view_x": [610, 750]}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                audit_space(dict(self.s, **settings), msp)

    def test_same_probe_cannot_certify_both_sides(self):
        msp = ezdxf.new(units=4).modelspace()
        self.s["covers"] = [self.cap, self.s["covers"][3]]
        for x1, x2, radius in ((252, 290, 66), (532, 570, 57)):
            for sign in (-1, 1):
                msp.add_line((x1, 877+sign*radius), (x2, 877+sign*radius))
        self.assertEqual(audit_space(self.s, msp)["metrics"]["1R"]["outer_wall"], -4)
        self.s["covers"][1].update(probe=[290, 252, 877], layer="0")
        result = audit_space(self.s, msp)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("PROBE_REUSED", codes(result))
        self.assertNotIn("measured_od", result["metrics"]["1R"])

    def test_inactive_layers_cannot_certify_dxf_boss(self):
        doc = ezdxf.new(units=4)
        msp = doc.modelspace()
        for layer, inactive in (("OLD", "off"), ("FROZEN", "freeze")):
            wrong = doc.layers.add(layer)
            getattr(wrong, inactive)()
            for y in (811, 943):
                msp.add_line((252, y), (290, y), dxfattribs={"layer": layer, "linetype": "CONTINUOUS"})
            self.assertIsNone(measured_boss(msp, [252, 290, 877]))
        for y in (820, 934):
            msp.add_lwpolyline([(252, y), (290, y)])
        self.assertEqual(measured_boss(msp, [252, 290, 877]), 114)

    def test_unconnected_points_are_not_edges(self):
        msp = ezdxf.new().modelspace()
        for y in (811, 943):
            msp.add_lwpolyline([(252, y), (270, y+1), (290, y)])
        self.assertIsNone(measured_boss(msp, self.cap["probe"]))

    def test_title_block_not_a_boss(self):
        msp = ezdxf.new(units=4).modelspace()
        # One edge from an adjacent seat and one from the title block are also symmetric.
        for y in (485, 639, 820, 304):
            msp.add_line((252,y), (290,y))
        self.assertIsNone(measured_boss(msp, [252,290,562]))
        r = audit_space(self.s, msp)
        self.assertEqual(r["metrics"]["3L"]["measured_od"], 154)

    def test_centerlines_do_not_hide_breakthrough(self):
        doc = ezdxf.new(units=4, setup=True)
        doc.layers.add("AXES", linetype="CENTER")
        msp = doc.modelspace()
        for sign in (-1, 1):
            for attrs in ({"linetype": "CENTER"}, {"layer": "AXES"}):
                msp.add_line((252,877+sign*66), (290,877+sign*66), dxfattribs=attrs)
            msp.add_line((251,877+sign*57), (291,877+sign*57))
        self.assertEqual(measured_boss(msp, self.cap["probe"]), 114)
        doc.units = 6
        with self.assertRaises(ValueError):
            audit_space(self.s, msp)

    def test_service_preconditions_and_full_exit(self):
        s = self.s["steps"]
        s[1], s[2] = s[2], s[1]
        self.assertIn("SERVICE_ORDER", codes(audit_space(self.s)))
        for travel in (-10, 90, -71):
            self.s["seals"][0]["travel"] = travel
            self.assertIn("SEAL_TRAVEL", codes(audit_space(self.s)))

    def test_cover_minimum_is_independent_of_seat(self):
        self.cap.update(od=124, min_wall=4)
        self.assertIn("THIN_WALL", codes(audit_space(self.s)))

    def test_caps_both_sides(self):
        r = audit_space(self.s)
        self.assertEqual(r["status"], "review")
        m = r["metrics"]
        for i, d in enumerate((28.5,31,38.5), 1):
            for side in ("L","R"):
                cap = m[f"{i}{side}"]
                self.assertAlmostEqual(cap["split_center"], d)
                self.assertEqual(cap["outer_wall"], 5)
                self.assertEqual(cap["inner_wall"], 8)
        self.assertEqual(m["1L"]["neighbors"]["2L"], 8)
        self.assertEqual(m["2R"]["neighbors"]["3R"], 13)
        self.assertNotIn("1R", m["1L"]["neighbors"])
        self.cap.update(angle=60, min_wall=6)
        self.s["covers"][1]["center"] = 135
        self.assertTrue({"SPLIT_HOLE","THIN_WALL","COVER_CLASH"} <= codes(audit_space(self.s)))

    def test_hole_edge_and_adjacent_tool_projection(self):
        self.cap.update(hole=18, tool_d=60, measured_od=130)
        self.assertTrue({"HOLE_BREAKOUT", "BOSS_OD", "TOOL_NEIGHBOR"} <= codes(audit_space(self.s)))

    def test_kin_tool_masks_and_missing_step(self):
        m = audit_space(self.s)["metrics"]
        self.assertEqual(m["1L"]["blocked_if_present"], [0,1,2,3,4,5])
        self.assertEqual(m["2L"]["blocked_if_present"], [1,2,3,4])
        self.assertEqual(m["3L"]["blocked_if_present"], [])
        self.s["steps"].remove("拆大带轮")
        self.assertIn("PULLEY_BLOCKS", codes(audit_space(self.s)))
        self.s["steps"].append("拆大带轮")
        self.assertIn("PULLEY_BLOCKS", codes(audit_space(self.s)))
        self.s["pulley"]["sweep"] = [-60,-33]
        self.assertNotIn("PULLEY_BLOCKS", codes(audit_space(self.s)))

    def test_web_hole_alignment_is_not_enough(self):
        # R88 - R57 leaves 1.5 mm, so even the 8 mm shank is blocked.
        self.cap["angle"] = 45
        self.assertIn(0, audit_space(self.s)["metrics"]["1L"]["shank_blocked"])
        self.s["pulley"]["bands"][1]["holes"] = [4,40,114,45]
        self.assertNotIn(0, audit_space(self.s)["metrics"]["1L"]["blocked_if_present"])

    def test_seal_and_coupling(self):
        self.s["steps"].remove("取K2")
        self.s["steps"].reverse()
        r = audit_space(self.s)
        self.assertEqual(sum(i["code"]=="KEY_SEAL" for i in r["issues"]), 2)
        self.assertIn("HUB_TRAVEL", codes(r))
        self.assertEqual(r["metrics"]["输出侧"]["margin"], -98)
        self.s["steps"].reverse()
        for shift, expected in ((0,-98), (98,0), (120,22)):
            self.s["couplings"][0]["retreat"] = shift
            r = audit_space(self.s)
            self.assertEqual(r["metrics"]["输出侧"]["margin"], expected)
            self.assertEqual("HUB_TRAVEL" in codes(r), expected <= 0)

    def test_spacers(self):
        for row, value in zip(self.s["spacers"], (-3.4, -2.4)):
            m = audit_space(self.s)["metrics"][row["id"]]
            self.assertAlmostEqual(m["radial"], .6)
            self.assertAlmostEqual(m["reversed_radial"], value)
            row["profile"].reverse()
            self.assertIn("SPACER_LIP", codes(audit_space(self.s)))
            row["profile"].reverse()

    def test_puller_radial_and_axial(self):
        m = audit_space(self.s)["metrics"]
        self.assertAlmostEqual(m["B1L"]["radial"], .555)
        for tool in self.s["pullers"]:
            tool["bite"] = 4
        r = audit_space(self.s)
        self.assertEqual({i["part"] for i in r["issues"] if i["code"]=="PULLER_FIT"},
                         {"B1L","B1R","B2L","B2R"})
        self.assertAlmostEqual(r["metrics"]["B3R"]["radial"], .93)
        self.s["pullers"][-1]["thickness"] = 15
        self.assertTrue(any(i["part"]=="B3R" for i in audit_space(self.s)["issues"]))

    def test_rail_position(self):
        rail = self.s["rails"][0]
        self.assertEqual(audit_space(self.s)["metrics"]["电机"]["margin"], 1.25)
        rail["origin"] = 40
        self.assertIn("RAIL_ORIGIN", codes(audit_space(self.s)))
        rail["origin"] = 27
        self.assertNotIn("RAIL_ORIGIN", codes(audit_space(self.s)))
        rail["stroke"] = 78
        self.assertIn("RAIL_STROKE", codes(audit_space(self.s)))

    def test_contact_and_gear_envelopes(self):
        self.assertNotIn("PENETRATION", codes(audit_space(self.s)))
        self.assertIn("VERIFY_CONTACT", codes(audit_space(self.s)))
        for kind in ("solid", "tooth"):
            self.s["pairs"][0].update(method=kind, volume=.00001)
            self.assertIn("PENETRATION", codes(audit_space(self.s)))

    def test_invalid_and_missing_inputs(self):
        for v in (True, float("nan"), -1):
            self.cap["hole"] = v
            with self.assertRaises(ValueError):
                audit_space(self.s)
        self.cap.pop("hole")
        self.assertIn("SPACE_INCOMPLETE", codes(audit_space(self.s)))
        with self.assertRaises(ValueError):
            audit_space({"source":"test","covers":[]})

    def test_opt_in_and_crosscheck(self):
        obj = gearbox_library.pl.load_catalog(ROOT / "examples/gearbox-course.json")
        self.assertNotIn("space", gearbox_library.check(obj)["assembly"])
        self.cap["pcd"] = 112
        obj["space"] = {"source":"test","covers":[self.cap]}
        report = gearbox_library.check(obj)
        self.assertEqual(report["status"], "course_blocked")
        self.assertIn("SPACE_CONFLICT", codes(report["assembly"]))
        self.assertFalse(report["formal_available"])


if __name__ == "__main__":
    unittest.main()
