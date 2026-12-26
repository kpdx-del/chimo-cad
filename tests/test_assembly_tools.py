"""Tool clearance regressions, including a fixture moved before unfastening."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from assembly_cycle import digest
from assembly_tools import _mapping, audit, expand


def tool():
    return dict(id="试杆", kind="paired", axis="-x", diameter=18, reach=75,
                origin=[-5, 2, 3], target="螺栓", remove="退", install="紧")


def fixture():
    def op(label, who, delta):
        return dict(id=label, move=who, by=delta, step=2)
    return dict(bounds={"螺栓":[-5, 0, 0, 0, 4, 6], "托座":[0,-4,-6,12,6,9],
                        "箱":[-10,-4,-6,-6,6,9], "带":[-12,-2,-2,-10,8,8]},
                flexible=["带"],
                remove=[dict(id="松带", hand=["带"], reason="人工卸下"),
                        op("整体提起", ["螺栓","托座"], [0,40,0]), op("退", ["螺栓"], [-25,0,0]),
                        op("寄放", ["托座"], [80,0,0])],
                install=[op("接回", ["托座"], [-80,0,0]), op("紧", ["螺栓"], [25,0,0]),
                         op("落位", ["螺栓","托座"], [0,-40,0]),
                         dict(id="装带", hand=["带"], reason="手动套回")])


class PoseTest(unittest.TestCase):
    def test_tool_follows_assembly_and_shifts_both_ways(self):
        plan = fixture()
        # The retainer travels to the service stand with the bolt.
        original = copy.deepcopy(plan)
        rows = list(expand(plan, [tool()]))
        self.assertEqual(plan, original)
        self.assertEqual([(r["phase"],r["stage"]) for r in rows], [("remove","退"),("install","紧")])
        for job in rows:
            self.assertEqual(job["length_mm"], 100)
            self.assertEqual(job["direction"], [-1,0,0])
            self.assertEqual(job["origin"], (-5,42,3))
            self.assertEqual(job["offsets"], {"托座":(0,40,0)})
            self.assertEqual(job["omit"], ["螺栓","带"])

    def test_parked_rigid_part_is_not_removed_as_a_flexible_part(self):
        p = fixture()
        p["remove"][0] = dict(id="移箱",move=["箱"],by=[-40,0,0],step=2)
        p["install"][-1] = dict(id="回箱",move=["箱"],by=[40,0,0],step=2)
        for row in expand(p, [tool()]):
            self.assertEqual(row["offsets"]["箱"], (-40,0,0))
            self.assertEqual(row["omit"], ["螺栓"])

    def test_static_uses_no_preceding_moves(self):
        home = dict(id="工位",kind="home",axis="+z",diameter=12,reach=63,origin=[0,0,-63])
        row, = expand(fixture(), [home])
        self.assertEqual((row["length_mm"],row["stage"],row["offsets"],row["omit"]),(63,None,{},[]))
        home.update(target="螺栓", origin=[-2,2,6])
        row, = expand(fixture(), [home])
        self.assertEqual(row["omit"], ["螺栓"])
        self.assertEqual(row["direction"],[0,0,1])

    def test_wrong_face_direction_or_steps_do_not_silently_clear(self):
        mutations=[dict(axis="x"), dict(axis="+x"), dict(origin=[-5,7,1]),
                   dict(origin=[-4,2,3]), dict(target="带"),dict(target="旧版本"),
                   dict(remove="紧"),dict(install="退"),dict(install="装带"),
                   dict(install="接回"),dict(kind="home"),dict(remove="整体提起"),
                   dict(axis="+x",origin=[0,2,3]),dict(kind="round"),dict(omit=["箱"]),
                   dict(reach=0),dict(diameter=False),dict(diameter=-1),dict(reach=float("nan"))]
        for change in mutations:
            with self.subTest(change=change),self.assertRaises(ValueError):
                list(expand(fixture(), [dict(tool(),**change)]))
        for key in ("remove","install","target","diameter","reach","axis"):
            spec = tool()
            del spec[key]
            with self.subTest(key=key),self.assertRaises(ValueError):
                list(expand(fixture(), [spec]))

    def test_both_nonaxial_and_multiple_targets_rejected(self):
        for change in [dict(move=["螺栓","托座"]), dict(by=[-25,0,3]),dict(by=[25,0,0])]:
            p = fixture()
            p["remove"][2].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                list(expand(p,[tool()]))

    def test_empty_and_duplicate_lists_rejected(self):
        for items in [[],[tool(),tool()],[dict(tool(),id=" ")]]:
            with self.assertRaises(ValueError):
                list(expand(fixture(),items))


class BindingTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.files = {k:root/k for k in ("plan","criteria","index","step","profile")}
        self.plan = json.loads((ROOT/"examples/assembly-cycle.json").read_text(encoding="utf8"))
        self.criteria = dict(source="独立限位",scope="fixture",inventory=["V-large","SI-L","K2"],
                             fixed=["SI-L","K2"],flexible=[],intact=[],
                             before=[["退轮","上提"],["落位","装轮"]],
                             gates=[dict(body="V-large",past="SI-L",axis="-x",reserve=1.5,
                                         exit="退轮",turn="上提",lower="落位",seat="装轮",max_step=2)])
        self.files["step"].write_bytes(b"test-only placeholder, no CAD kernel")
        self.index = dict(expected=3, received=3, invalid=[],failed=[],sha=digest(self.files["step"]),
                          details=[dict(name=n,index=i,ok=True,volume=10) for i,n in enumerate(self.plan["bounds"],1)])
        self.profile = dict(source="仅验证输入和派工",units="mm",checks=[
            dict(id="小套筒",kind="paired",origin=[-129.5,0,0],axis="-x",target="V-large",
                 diameter=30,reach=90,remove="退轮",install="装轮")])
        self.prepare()

    def prepare(self):
        for name in ("plan","criteria","index"):
            self.files[name].write_text(json.dumps(getattr(self,name)),encoding="utf8")
        for name,p in self.files.items():
            if name!="profile":
                self.profile[name+"_sha256"]=digest(p)
        self.files["profile"].write_text(json.dumps(self.profile),encoding="utf8")

    def test_bind_member_names_and_indices(self):
        names=self.plan["bounds"]
        _mapping(self.index,names)
        for change in (dict(ok=False),dict(index=True),dict(index=2),dict(index=0),dict(name="K2"),dict(volume=0)):
            case=copy.deepcopy(self.index)
            case["details"][0].update(change)
            with self.assertRaises(ValueError):
                _mapping(case,names)
        for change in (dict(failed=None),dict(invalid=["K2"]),dict(received=3.0)):
            with self.assertRaises(ValueError):
                _mapping(dict(self.index,**change),names)

    def test_wrong_source_or_units_or_index_sha_rejected(self):
        for field,value in (("source"," "),("units","in")):
            old=self.profile[field]
            self.profile[field]=value
            self.prepare()
            with self.assertRaises(ValueError):
                audit(**self.files)
            self.profile[field]=old
        self.index["sha"]="b"*64
        self.prepare()
        with self.assertRaises(ValueError):
            audit(**self.files)

    def test_every_bound_input_is_checked_before_loading_step(self):
        for key in ("plan","criteria","step","index"):
            f=self.files[key]
            original=f.read_bytes()
            f.write_bytes(original+b" ")
            with self.assertRaisesRegex(ValueError,"版本不一致"):
                audit(**self.files)
            f.write_bytes(original)

    def test_blocked_cycle_cannot_supply_tool_poses(self):
        self.plan["remove"][0]["by"][0]=-52
        self.plan["install"][-1]["by"][0]=52
        self.prepare()
        with self.assertRaisesRegex(ValueError,"已阻断"):
            audit(**self.files)

    def test_axial_parking_is_not_unfastening(self):
        # The park move on this model points along -x too. Both ends are legal
        # moves, but only the independent gate identifies the operating station.
        for d,a in [("退轮","复取"), ("停放","装轮"), ("停放","复取")]:
            self.profile["checks"][0].update(remove=d,install=a)
            self.prepare()
            with self.subTest(remove=d,install=a), patch("assembly_tools._measure",return_value=("unit",[])) as kernel:
                with self.assertRaisesRegex(ValueError,"交接"):
                    audit(**self.files)
                kernel.assert_not_called()

    def test_unbound_paired_operation_requires_an_independent_gate(self):
        self.criteria["gates"]=[]
        self.prepare()
        with patch("assembly_tools._measure",return_value=("unit",[])) as kernel:
            with self.assertRaisesRegex(ValueError,"交接"):
                audit(**self.files)
            kernel.assert_not_called()

    def test_status_uses_obstacles_and_preserves_review_limit(self):
        def kernel(step,index,bounds,jobs):
            for j in jobs:
                self.assertEqual(j["length_mm"],145)
                j["blocked"]=[{"body":"K2"}] if j["phase"]=="install" else []
            return "unit",jobs
        with patch("assembly_tools._measure",side_effect=kernel):
            rep=audit(**self.files)
        self.assertEqual((rep["blocked"],rep["status"],rep["formal_available"]),(1,"blocked",False))
        self.assertEqual(len(rep["binding"]),5)
        self.assertEqual(rep["scope"],"fixture")
        self.assertIn(self.plan["pending"][0],rep["pending"])
        self.assertFalse(rep["results"][0]["blocked"])

    def test_changed_input_during_measurement_is_rejected(self):
        def kernel(step,index,bounds,jobs):
            self.files["step"].write_bytes(b"changed")
            return "unit",jobs
        with patch("assembly_tools._measure",side_effect=kernel), self.assertRaisesRegex(ValueError,"有变动"):
            audit(**self.files)


if __name__=="__main__":
    unittest.main()
