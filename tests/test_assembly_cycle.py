"""Directed regression checks. Reference limits use measured axial stations, not audit output."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from assembly_cycle import _schedule, audit_cycle
from assembly_space import audit_space
from cycle_solids import _interval_hits, _native_bounds, _parse, _program, _transform, compare
from cycle_batches import _ranges, _stamp, _verify, _window, run_blocks


def sample():
    return json.loads((ROOT/"examples"/"assembly-cycle.json").read_text(encoding="utf8"))


def codes(report):
    return {r["code"] for r in report["issues"]}


def independent():
    return dict(source="轮缘 -66.5，轴端 -120，侧向转移净距 1.5 mm 的独立试验约定",scope="fixture",
                inventory=["V-large","SI-L","K2"], fixed=["SI-L","K2"], flexible=[], intact=[],
                before=[["退轮","上提"],["落位","装轮"]],
                gates=[dict(body="V-large",past="SI-L",axis="-x",reserve=1.5,exit="退轮",turn="上提",
                            lower="落位",seat="装轮",max_step=2)])


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.p = sample()

    def test_public_pulley_examples_catch_reentry_even_with_correct_endpoints(self):
        # Measured rim -66.5, shaft end -120. Both routes clear by 1.5
        # at the named checkpoints and return to zero. Only the inward
        # handoff loses clearance, in both removal and installation.
        folder = ROOT / "examples" / "pulley"
        with tempfile.TemporaryDirectory() as scratch:
            for case, code, status, minimum in (
                ("inward", 1, "blocked", -1.5), ("outward", 0, "review", 1.5),
            ):
                with self.subTest(case=case):
                    out = Path(scratch) / case
                    cmd = [sys.executable, "-B", "-X", "utf8", "-S",
                           str(ROOT / "scripts" / "assembly_cycle.py"),
                           str(folder / (case + ".json")), "--plan-only",
                           "--criteria", str(folder / "criteria.json"), "--out", str(out)]
                    run = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=30)
                    self.assertEqual(run.returncode, code, run.stdout + run.stderr)
                    result = json.loads((out / "report.json").read_text(encoding="utf-8"))
                    self.assertEqual(result["method"], "plan")
                    self.assertEqual(result["status"], status)
                    self.assertFalse(result["formal_available"])
                    self.assertEqual([p["gap"] for p in result["checks"]], [1.5, 1.5])
                    self.assertEqual([g["minimum_mm"] for g in result["gates"]], [minimum] * 2)
                    self.assertEqual(result["return_error_mm"], 0)
                    locations = {i["location"] for i in result["issues"]
                                 if i["code"] == "GATE_CLEARANCE"}
                    self.assertEqual(locations, {"D.shift", "A.return"} if code else set())

    def test_pass_is_only_plan_review(self):
        r = audit_cycle(self.p)
        self.assertEqual((r["status"], r["method"], r["formal_available"]), ("review", "plan", False))
        self.assertEqual(list(r["parking"]["V-large"]), [-295, 0, 200])
        self.assertEqual([z["gap"] for z in r["checks"]], [1.5, 1.5])
        self.assertEqual(r["return_error_mm"], 0)
        self.assertFalse(r["issues"])
        self.assertTrue(r["pending"])

    def test_silhouette_matters_in_both_directions(self):
        # -66.5 is the rim edge. The hub face at -69 cannot clear the rim by itself.
        for travel, gap in ((52, -1.5), (53.5, 0), (54, 0.5), (55, 1.5)):
            self.p["remove"][0]["by"][0] = -travel
            self.p["install"][-1]["by"][0] = travel
            with self.subTest(travel=travel):
                r = audit_cycle(self.p)
                self.assertEqual([z["gap"] for z in r["checks"]], [gap, gap])
                self.assertEqual(sum(i["code"] == "HANDOFF_SHORT" for i in r["issues"]), 2 if travel < 55 else 0)

    def test_right_cover_differs_by_model_revision(self):
        for end, move, margin in ((436,150,-.5), (436,152,1.5), (445,152,-7.5), (445,161,1.5)):
            p = self.p
            p["bounds"]["SI-L"] = [-14,-41,-41,end,41,41]
            p["bounds"]["V-large"] = [285.5, -86,-86,327,86,86]
            p["remove"][0]["by"][0] = move
            p["install"][2]["by"][0] = -move
            for z in p["transfers"]:
                z["axis"] = "+x"
            with self.subTest(end=end, travel=move):
                r = audit_cycle(p)
                self.assertEqual([z["gap"] for z in r["checks"]], [margin,margin])
                self.assertEqual(("HANDOFF_SHORT" in codes(r)), margin < 1.5)

    def test_unverified_directions_do_not_silently_pass(self):
        self.p["transfers"].pop()
        self.assertIn("CYCLE_INCOMPLETE", codes(audit_cycle(self.p)))
        self.p["install"].clear()
        r = audit_cycle(self.p)
        self.assertTrue({"CYCLE_MISSING","CYCLE_ORDER","NOT_RESTORED","CYCLE_PART_MISSING"} <= codes(r))

    def test_order_and_turn_are_independent_of_return_pose(self):
        rows = self.p["install"]
        rows[0],rows[1] = rows[1],rows[0]
        self.assertIn("CYCLE_ORDER", codes(audit_cycle(self.p)))
        rows[0]["id"] = "另一步"
        self.assertIn("HANDOFF_MISSING", codes(audit_cycle(self.p)))

    def test_inventory_and_module(self):
        p = self.p
        p["bounds"]["附属件"] = [-103, 0, 0, -100, 9, 6]
        self.assertIn("CYCLE_PART_MISSING", codes(audit_cycle(p)))
        p["intact"] = [["附属件","V-large"]]
        self.assertIn("SPLIT_MODULE", codes(audit_cycle(p)))
        for row in p["remove"]+p["install"]:
            row["move"].append("附属件")
        self.assertFalse(codes(audit_cycle(p)))

    def test_temporary_position_retained(self):
        p = self.p
        p["bounds"]["盖"] = [-57, -66,-66, -11.5,66,66]
        p["remove"].insert(2, dict(id="退盖",move=["盖"],by=[-110,0,0],step=5))
        p["install"].insert(1, dict(id="装盖",move=["盖"],by=[110,0,0],step=5))
        r, tasks = _schedule(p)
        self.assertIn("STILL_IN_WORKSPACE", codes(r))
        self.assertIn("V-large", tasks[2]["pairs"]["盖"])
        self.assertIn("V-large", tasks[5]["pairs"]["盖"])
        p["remove"][1]["by"][2] = 365
        p["install"][2]["by"][2] = -365
        _, tasks = _schedule(p)
        self.assertNotIn("V-large", tasks[2]["pairs"]["盖"])

    def test_deformed_belt_requires_a_separate_manual_phase(self):
        p = self.p
        p["flexible"] = ["K2"]
        p["fixed"] = ["SI-L"]
        self.assertIn("FLEX_MISSING", codes(audit_cycle(p)))
        p["remove"].insert(0, dict(id="脱开",hand=["K2"],reason="弹性带的合成替身"))
        p["install"].append(dict(id="张紧",hand=["K2"],reason="等效工序"))
        r,tasks = _schedule(p)
        self.assertEqual(len(tasks), 6)
        self.assertNotIn("K2", tasks[-1]["obstacles"])
        self.assertNotIn("FLEX_MISSING", codes(r))
        p["remove"][0]["hand"] = ["V-large"]
        with self.assertRaises(ValueError):
            audit_cycle(p)

    def test_bad_fields(self):
        for field, value in (("units","m"), ("source",""), ("before",{}), ("pending",""), ("fixed",["K2"]*2),
                             ("transfers",{}), ("intact",""), ("unknown",True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                audit_cycle(dict(self.p, **{field:value}))
        for value in (True, float("nan"), 0, -2, float("inf"), .000001):
            self.p["remove"][0]["step"] = value
            with self.assertRaises(ValueError):
                audit_cycle(self.p)
        for by in ([0,0,0], [2,3,0], [2,True,0], [2,3]):
            p = sample()
            p["remove"][0]["by"] = by
            with self.assertRaises(ValueError):
                audit_cycle(p)

    def test_safe_opt_in(self):
        spec = dict(source="synthetic", steps=["开箱"], pairs=[dict(id="座",method="solid",volume=0)])
        r = audit_space(spec)
        self.assertIn("cycle", r["untested"])
        self.assertIn("CYCLE_UNVERIFIED", codes(r))
        self.p["install"][-1]["by"][0] = 54
        with patch("subprocess.run", side_effect=AssertionError):
            r = audit_space(dict(spec,cycle=self.p))
        self.assertEqual(r["status"], "blocked")
        self.assertIn("solid_motion",r["untested"])
        self.assertIn("NOT_RESTORED", codes(r))
        self.assertEqual(r["cycle"]["return_error_mm"],1)

    def test_gate_checked_at_turn_not_just_after_retreat(self):
        self.assertFalse(codes(audit_cycle(self.p, independent())))
        for extra in (1,3):
            p = sample()
            p["remove"].insert(1,dict(id="回移",move=["V-large"],by=[extra,0,0],step=1))
            p["remove"].insert(3,dict(id="补偿",move=["V-large"],by=[-extra,0,0],step=1))
            r = audit_cycle(p, independent())
            self.assertEqual(r["return_error_mm"],0)
            self.assertIn("HANDOFF_LOST",codes(r))
            self.assertIn("GATE_CLEARANCE",codes(r))
            self.assertAlmostEqual(r["gates"][0]["minimum_mm"],1.5-extra)

    def test_split_lift_and_descent_keep_the_gate_active(self):
        # Z=2 is still deep inside the 160.25+25 projection. Calling it "lift"
        # does not make the following 3 mm axial push safe.
        for phase in ("remove", "install"):
            p = sample()
            rows = [dict(id=k, move=["V-large"], by=d, step=t) for k,d,t in [
                ("上提",[0,0,2],2), ("内推",[3,0,0],1), ("跨过",[0,0,180],180),
                ("外退",[-3,0,0],1), ("续提",[0,0,18],2)]]
            if phase=="install":
                rows[0]["id"]="落位"
                rows.reverse()
                for r in rows:
                    r["by"] = [-v for v in r["by"]]
            p[phase][1:2] = rows
            r = audit_cycle(p,independent())
            self.assertEqual(r["return_error_mm"],0)
            self.assertEqual(r["status"],"blocked")
            self.assertTrue({"GATE_CLEARANCE","SAMPLE_TOO_COARSE"} <= codes(r))
            self.assertEqual(min(x["minimum_mm"] for x in r["gates"]),-1.5)
            if phase=="remove":
                self.assertIn("HANDOFF_LOST",codes(audit_cycle(p)))

    def test_separated_rack_and_reentry(self):
        p = self.p
        shift = dict(id="远处横移",move=["V-large"],by=[3,0,0],step=3)
        undo = dict(shift,id="远处回移",by=[-3,0,0])
        p["remove"][2:2]=[shift,undo]
        self.assertFalse(codes(audit_cycle(p,independent())))
        # Both endpoints of the next stroke are outside the transverse box.
        # Crossing the entire interface in between must not bypass the gate.
        p["remove"][3:3]=[dict(shift,id="下穿",by=[0,0,-400],step=2),
                            dict(shift,id="上穿",by=[0,0,400],step=2)]
        self.assertIn("GATE_CLEARANCE",codes(audit_cycle(p,independent())))

    def test_manual_step_names_do_not_guarantee_belt_coverage(self):
        p,c = self.p,independent()
        belts = ["带1","带2","带3","带4"]
        p["flexible"]=c["flexible"]=belts
        c["inventory"]+=belts
        p["bounds"].update({n:[-100,-20,-20,-90,20,20] for n in belts})
        p["remove"].insert(0,dict(id="卸带",hand=belts,reason="手工卸带"))
        p["install"].append(dict(id="挂带",hand=belts,reason="手工复装"))
        c["before"] += [["卸带","退轮"],["装轮","挂带"]]
        self.assertIn("FLEX_SCOPE_UNVERIFIED",codes(audit_cycle(p,c)))
        c["members"]={"卸带":belts,"挂带":belts}
        self.assertFalse(codes(audit_cycle(p,c)))
        p["remove"][0]["hand"]=belts[:1]
        p["remove"].insert(2,dict(id="剩余",hand=belts[1:],reason="晚卸三根"))
        r=audit_cycle(p,c)
        self.assertIn("STEP_MEMBERS",codes(r))
        self.assertNotIn("FLEX_MISSING",codes(r))
        self.assertEqual(r["status"],"blocked")

    def test_cannot_drop_gate_change_fixed_or_enlarge_step(self):
        self.p["transfers"].clear()
        self.p["remove"][1]["step"] = 390
        c = independent()
        c["inventory"].append("端盖")
        r = audit_cycle(self.p, c)
        self.assertTrue({"SCOPE_MISMATCH","GATE_MISSING","SAMPLE_TOO_COARSE"} <= codes(r))
        r = audit_space(dict(source="四带",cycle=sample(),cycle_criteria=independent()))
        self.assertIn("CYCLE_UNVERIFIED", codes(r))

    def test_coarse_reverse_key_path_is_automatically_refined(self):
        p = dict(source="四带版电机键与轴",units="mm",fixed=["轴"],before=[],transfers=[],
                 bounds={"K1":[-123,-534.91,14,-73,-524.91,22],"轴":[-143,-548.91,-19,-63,-510.91,19]},
                 remove=[dict(id="压入轴内",move=["K1"],by=[0,0,-300],step=300)],
                 install=[dict(id="返回",move=["K1"],by=[0,0,300],step=300)])
        r, tasks = _schedule(p)
        for t in tasks:
            self.assertEqual(t["detail"]["original_positions"],2)
            self.assertGreater(t["count"],2)
            self.assertTrue(any(-41 < t["pose"]["K1"][2]+k*t["delta"][2]/(t["count"]-1) < 0
                                for k in range(t["count"])))


class EvidenceTest(unittest.TestCase):
    def test_dual_evidence(self):
        report = audit_cycle(sample())
        item = ("V-large","K2")
        compare(report, {"id":"上提"}, {}, {item:[[81,20.1]]}, {})
        self.assertIn("ENGINE_DIFFERENCE",codes(report))
        self.assertEqual(report["status"],"review")
        compare(report, {"id":"上提"}, {item:[81]}, {}, {})
        self.assertEqual(report["status"],"blocked")
        self.assertIn("PATH_COLLISION",codes(report))

    def test_coverage_and_interval_indexes(self):
        t = dict(pairs={"轮":["轴"]},count=101,distance=200.,detail={"id":"抬升"})
        pair = dict(a="轮",b="轴",unchecked_steps=0,overlap_intervals=[[126,128]],first_contact=126)
        row = dict(steps=101,pairs_tested=1,pairs_culled=0,pairs=[pair],measurements=101)
        self.assertEqual(_interval_hits(row,"轮",t),{("轮","轴"):[63,64]})
        for bad in (dict(steps=100),dict(pairs_culled=1),dict(steps=102),dict(measurements=0),
                    dict(pairs=[dict(pair,first_contact=127)]),
                    dict(pairs=[dict(pair,unchecked_steps=1)]),dict(pairs=[dict(pair,b="别的轴")])):
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                _interval_hits(dict(row,**bad),"轮",t)

    def test_missing_or_reset_receipt(self):
        report,tasks = _schedule(sample())
        commands,tags = _program(tasks)
        self.assertTrue(any(c["command"] == "inspect.sweep_clearance" for c in commands))
        self.assertEqual(sum(c["command"] == "occurrence.move" for c in commands), 6)
        self.assertEqual(tags[0],"start")
        self.assertEqual(tags[-1],"end")
        with self.assertRaises(ValueError):
            _parse([],tags,tasks,{})
        with self.assertRaises(ValueError):
            _transform({},[-55,0,200],"轮")
        with self.assertRaises(ValueError):
            _transform({},[0,9e-6,0],"未回零")
        with self.assertRaises(ValueError):
            _native_bounds(dict(bodies=[],body_count=0),sample()["bounds"])

    def test_missing_candidates_need_separate_native_proof(self):
        t = dict(pairs={"轮":["轴","键"]},count=91,distance=180.,detail={"id":"上提"},
                 delta=(0.,0.,180.),pose={"轮":(-52.,0.,2.),"轴":(0.,)*3,"键":(0.,)*3})
        bb = {"轮":[-129.5,-160.25,-160.25,-66.5,160.25,160.25],
              "轴":[-120,-25,-25,35,25,25],"键":[-120,-4,11,-75,4,18]}
        raw = dict(steps=91,pairs_culled=2,pairs_tested=0,pairs=[],measurements=0)
        with self.assertRaisesRegex(ValueError,"缺测"):
            _interval_hits(raw,"轮",t,bb)
        t["pose"]["轮"] = (-55.,0.,2.)
        self.assertEqual(_interval_hits(raw,"轮",t,bb),{})


class CheckpointTest(unittest.TestCase):
    @staticmethod
    def cmds():
        state = dict(command="component.list",params={"compact":True,"bodies":True})
        move = dict(command="occurrence.move",params=dict(occurrence="轮:1",space="world",translate=[-55,0,0]))
        check = dict(command="inspect.sweep_clearance",params=dict(to=180,step=1,against=["轴"]))
        return [state, dict(command="inspect.interference",params={}), move, *([check]*16), state]

    @staticmethod
    def view(dx):
        m = [[1,0,0,0],[0,1,0,0],[0,0,1,0],[dx,0,0,1]]
        occ = dict(id=19,name="轮:1",parent=0,transform=m)
        return dict(components=[dict(id=2,bodies=["轮"],parent=0,occurrences=[occ])])

    def test_disjoint_ranges_replay_exactly_the_prior_translations(self):
        cmds = self.cmds()
        ranges = list(_ranges(cmds))
        self.assertGreater(len(ranges),1)
        reassembled = []
        for i,j in ranges:
            part, off = _window(cmds,i,j)
            self.assertEqual(part[0],cmds[0])
            self.assertEqual(part[off-1],cmds[0])
            self.assertEqual(part[1:off-1],[cmds[2]] if i else [])
            reassembled.extend(part[off:-1])
        self.assertEqual(reassembled,cmds)

    def test_real_schedule_can_be_reused_after_json_roundtrip(self):
        _, tasks = _schedule(sample(), independent())
        cmds, _ = _program(tasks)
        self.assertEqual(cmds,json.loads(json.dumps(cmds)))
        for i,j in _ranges(cmds):
            part, _ = _window(cmds,i,j)
            self.assertEqual(part,json.loads(json.dumps(part)))

    def test_block_signature_includes_model_and_program_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for name in ("program","receipt"):
                (p/(name+".json")).write_text("{}",encoding="utf8")
            self.assertNotEqual(_stamp(p,0,4,2,"first"), _stamp(p,0,4,2,"second"))

    def test_checkpoint_must_observe_all_previous_positions(self):
        cmds = self.cmds()
        part, off = _window(cmds,10,11)
        times = [dict(command=c["command"], index=k, ms=1.) for k,c in enumerate(part)]
        obs = self.view(-55)
        move = dict(occurrence=19,transform=obs["components"][0]["occurrences"][0]["transform"])
        rows = [self.view(0),move,obs,{},obs]
        self.assertEqual(off,3)
        self.assertEqual(_verify(part,dict(results=rows,timings=times),{"轮":None},None),{"轮":19})
        for k,row in [(1,dict(move,reverted=True)), (2,self.view(0)), (4,self.view(-54)), (4,dict(obs,pending_moves=True))]:
            test = list(rows)
            test[k] = row
            with self.subTest(k=k), self.assertRaises(ValueError):
                _verify(part,dict(results=test,timings=times),{"轮":None},None)

    def test_changed_source_does_not_restart_in_old_checkpoint_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"old").mkdir()
            (p/"out").mkdir()
            (p/"old"/"manifest.json").write_text('{"model_sha256":"different"}',encoding="utf8")
            (p/"part.sc").write_bytes(b"test")
            with self.assertRaisesRegex(ValueError,"分段目录"):
                run_blocks(None,p/"part.sc",p/"out",self.cmds(),{"轮":None},p/"old","unit")
            self.assertFalse((p/"out"/"motion.json").exists())


if __name__ == "__main__":
    unittest.main()
