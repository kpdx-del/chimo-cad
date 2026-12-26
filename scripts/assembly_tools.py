"""Check straight tool access at home, removal and insertion in a named STEP assembly.

All coordinates and lengths in mm. 'paired' tools translate with a single target
along a world axis. OCP is imported only when actually measuring solids.
"""
import argparse
import json
import math
from pathlib import Path

from assembly_checks import _number
from assembly_cycle import AXES, EPS, ZERO, _add, _fields, _require, _vec, audit_cycle, digest


def _text(v):
    _require(isinstance(v, str) and v.strip(), "名称及来源不能为空")
    return v


def _seats(plan):
    """At removal use the start pose. At installation use the end pose."""
    pose = {n: ZERO for n in plan["bounds"]}
    absent = set()
    for phase in ("remove", "install"):
        for row in plan[phase]:
            if "hand" in row:
                if phase == "remove":
                    absent.update(row["hand"])
                else:
                    absent.difference_update(row["hand"])
                continue
            previous = pose.copy()
            for n in row["move"]:
                pose[n] = _add(pose[n], row["by"])
            yield row["id"], (phase, row, previous if phase == "remove" else pose.copy(), sorted(absent))


def expand(plan, checks):
    """Expand an already audited cycle into fully posed probe requests."""
    seats = dict(_seats(plan))
    parts = plan["bounds"]
    fields = {"id", "kind", "origin", "axis", "diameter", "reach"}
    _require(isinstance(checks, list) and checks, "工具清单不能为空")
    ids = set()
    for spec in checks:
        _fields(spec, fields | {"target", "remove", "install"}, fields)
        label = _text(spec["id"])
        _require(label not in ids, f"重复工具编号 {label}")
        ids.add(label)
        axis = _text(spec["axis"])
        _require(axis in AXES, "axis 应为带正负号的世界坐标轴")
        i, sign = AXES[axis]
        direction = [sign if j == i else 0 for j in range(3)]
        origin = _vec(spec["origin"])
        diameter = _number(spec["diameter"], positive=True)
        reach = _number(spec["reach"], positive=True)
        part = _text(spec["target"]) if "target" in spec else None
        if part is not None:
            _require(part in parts and part not in plan.get("flexible", []), f"{label} 缺少刚性目标")
            box = parts[part]
            front = box[i+3] if sign == 1 else box[i]
            _require(abs(origin[i]-front) <= EPS and all(
                box[j]-EPS <= origin[j] <= box[j+3]+EPS for j in range(3)),
                f"{label} 试杆起点必须在目标外端面范围内")
        base = dict(id=label, diameter_mm=diameter, direction=direction, target=part)
        if spec["kind"] == "home":
            _require(not ({"remove","install"} & spec.keys()), "在位试杆不能带工步")
            yield dict(base, phase="home", stage=None, origin=origin, length_mm=reach,
                       offsets={}, omit=[part] if part else [])
            continue
        _require(spec["kind"] == "paired" and part is not None and {"remove","install"} <= spec.keys(),
                 "成对移动必须指定刚性目标和拆装两步")
        for phase, factor in (("remove", 1), ("install", -1)):
            name = _text(spec[phase])
            _require(name in seats, f"工具工步不存在 {name}")
            actual, step, pose, off = seats[name]
            vector = step["by"]
            _require(phase == actual and step["move"] == [part] and sign*vector[i]*factor > 0
                     and all(vector[j] == 0 for j in range(3) if j != i),
                     f"{name} 必须是同一紧固件的单件轴向退出或装入")
            origin_now = _add(origin, pose[part])
            length = _number(reach + abs(vector[i]), positive=True)
            yield dict(base, phase=phase, stage=name, origin=origin_now, length_mm=length,
                       offsets={n: v for n,v in pose.items() if any(v) and n != part and n not in off},
                       omit=[part, *off])


def _measure(step, index, bounds, jobs):
    from OCP import __version__ as version
    from OCP.STEPControl import STEPControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.BRepBndLib import BRepBndLib
    from OCP.Bnd import Bnd_Box
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
    from OCP.TopLoc import TopLoc_Location

    def solids(obj):
        it = TopExp_Explorer(obj, TopAbs_SOLID)
        while it.More():
            yield it.Current()
            it.Next()

    def box(obj):
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(obj, b, False, False)
        return (*b.CornerMin().Coord(), *b.CornerMax().Coord())

    def volume(obj):
        _require(BRepCheck_Analyzer(obj).IsValid(), "无效 STEP 实体或共体")
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(obj, props, 1e-9, True)
        return _number(props.Mass(), positive=True)

    reader = STEPControl_Reader()
    _require(reader.ReadFile(str(step)) == IFSelect_RetDone and reader.TransferRoots(), "STEP 读取失败")
    shapes = list(solids(reader.OneShape()))
    _require(len(shapes) == len(bounds), "STEP 实体数不符")
    table = {}
    for entry in index["details"]:
        part = entry["name"]
        shape = shapes[entry["index"]-1]
        actual = box(shape)
        # Mapping checks. These tolerances do not filter out small common volumes.
        _require(max(abs(x-y) for x,y in zip(actual, bounds[part], strict=True)) <= 1e-6
                 and math.isclose(volume(shape), _number(entry["volume"], positive=True), rel_tol=1e-8),
                 f"{part} STEP 尺寸或体积不符")
        table[part] = shape, actual

    result = []
    for job in jobs:
        axis = job["direction"]
        i = next(i for i,x in enumerate(axis) if x)
        origin = job["origin"]
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*origin), gp_Dir(*axis)),
                                      job["diameter_mm"]/2, job["length_mm"]).Shape()
        tool_box = box(tool)
        hits = []
        tested = 0
        for part, (shape, bound) in table.items():
            if part in job["omit"]:
                continue
            delta = job["offsets"].get(part, ZERO)
            if any(bound[j]+delta[j] > tool_box[j+3]+EPS or
                   bound[j+3]+delta[j] < tool_box[j]-EPS for j in range(3)):
                continue
            tested += 1
            move = gp_Trsf()
            move.SetTranslation(gp_Vec(*delta))
            op = BRepAlgoAPI_Common(tool, shape.Moved(TopLoc_Location(move)))
            _require(op.IsDone(), f"{job['id']} 与 {part} 的共体计算失败")
            shared = list(solids(op.Shape()))
            if shared:
                distance = min(axis[i]*(box(s)[i if axis[i] == 1 else i+3]-origin[i]) for s in shared)
                hits.append(dict(body=part, from_mm=distance, volume_mm3=sum(volume(s) for s in shared)))
        result.append(dict(job, compared=len(table)-len(job["omit"]), exact=tested,
                           blocked=sorted(hits,key=lambda item: (item["from_mm"], item["body"]))))
    return version, result


def _mapping(index, names):
    rows = index["details"]
    _require(isinstance(rows, list)
             and type(index["received"]) is int and type(index["expected"]) is int
             and index["received"] == index["expected"] == len(rows) == len(names)
             and index["invalid"] == [] and index["failed"] == []
             and all(isinstance(r, dict) and type(r["index"]) is int and r["ok"] is True
                     and _number(r["volume"], positive=True) > 0 for r in rows)
             and set(names) == {r["name"] for r in rows}
             and {r["index"] for r in rows} == set(range(1,len(rows)+1)), "STEP 实体清单不一致")


def audit(profile, *, plan, criteria, step, index):
    files = dict(profile=profile, plan=plan, criteria=criteria, step=step, index=index)
    stamps = {k:digest(f) for k,f in files.items()}
    def read(f):
        return json.loads(f.read_text(encoding="utf-8-sig"))
    spec = read(profile)
    fields = {"source","units","plan_sha256","step_sha256","criteria_sha256","index_sha256","checks"}
    _fields(spec, fields, fields)
    _text(spec["source"])
    _require(spec["units"] == "mm" and all(spec[k+"_sha256"] == stamps[k] for k in ("plan","step","criteria","index")),
             "单位、模型、清单或工序版本不一致")
    data, mapping = read(plan), read(index)
    _require(mapping["sha"] == stamps["step"], "STEP 的摘要与清单不符")
    acceptance = read(criteria)
    report = audit_cycle(data, acceptance)
    _require(report["scope"] in ("assembly","fixture") and report["status"] == "review",
             "请先处理未验证或已阻断的工序")
    _mapping(mapping, data["bounds"])
    jobs = list(expand(data,spec["checks"]))
    # Parking a removed bolt can point along the same axis as withdrawing it.
    # Check both names against ONE independent gate before calling the kernel.
    gates = {(g["body"], g["axis"], g["exit"], g["seat"]) for g in acceptance["gates"]}
    for item in spec["checks"]:
        if item["kind"] == "paired":
            key = (item["target"], item["axis"], item["remove"], item["install"])
            _require(key in gates, f"{item['id']} 拆出、装入须与同一独立交接规则的目标及轴向一致")
    version, results = _measure(step,mapping,data["bounds"],jobs)
    _require(all(digest(f) == stamps[k] for k,f in files.items()), "复核过程中输入文件有变动")
    hits = sum(bool(x["blocked"]) for x in results)
    return dict(status="blocked" if hits else "review", source=spec["source"], method="STEP cylinder",
                units="mm", formal_available=False, ocp=version, binding=stamps, results=results,
                blocked=hits, scope=report["scope"], plan_issues=report["issues"],
                pending=report["pending"],
                limits="只测指定直杆通道。相切、装拆受力、真实工具形状、旋转、锁紧、未建模件及工艺顺序须结合整机报告另核。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",type=Path)
    for field in ("plan","criteria","step","index","out"):
        parser.add_argument("--"+field, type=Path, required=True)
    args = vars(parser.parse_args())
    out = args.pop("out")
    try:
        _require(not out.exists(), "请使用新的报告文件名")
        result = audit(**args)
        with out.open("x", encoding="utf8") as f:
            json.dump(result,f,indent=2,ensure_ascii=False,allow_nan=False)
        print(result["status"], result["blocked"], "/", len(result["results"]), out)
        return int(result["status"] == "blocked")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError, OverflowError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    raise SystemExit(main())
