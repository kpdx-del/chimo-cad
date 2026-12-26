"""Two independent geometry engines on a shared set of orthogonal moves, in mm."""
import importlib.metadata
import itertools
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time

from assembly_checks import _number
from assembly_cycle import (ZERO, EPS, _add, _box, _fields, _overlap, _require,
                            _refine, _schedule, _swept, _vec, digest, issue)

# A measurement threshold inherited from the archived motion trial, not a fit tolerance.
LEGACY_MM3 = 1e-5


def _write(file, obj):
    file.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def _read(file):
    return json.loads(file.read_text(encoding="utf-8-sig"))


def _build(row, segments, md):
    _require(isinstance(row, list) and row, "无效旧几何表达")
    op, *p = row
    if op in ("add", "cut", "common"):
        u, v = p
        a, b = _build(u, segments, md), _build(v, segments, md)
        return a + b if op == "add" else a - b if op == "cut" else a ^ b
    if op == "rev":
        y, xr, z = p
        points = [(r, x) for x, r in (_vec(v, 2) for v in xr)]
        _require(len(points) >= 3 and min(p[0] for p in points) >= 0, "回转轮廓无效")
        if sum(r*b-x*a for (r,x),(a,b) in zip(points,points[1:]+points[:1])) < 0:
            points.reverse()
        return md.Manifold.revolve(md.CrossSection([points]), segments).transform(
            [[0, 0, 1, 0], [1, 0, 0, _number(y)], [0, 1, 0, _number(z)]])
    if op == "box":
        x, X, y, Y, z, Z = _vec(p, 6)
        _require(x < X and y < Y and z < Z, "长方体非正尺寸")
        return md.Manifold.cube((X-x, Y-y, Z-z)).translate((x, y, z))
    if op == "v":
        x, y, z, Z, r = _vec(p, 5)
        _require(r > 0 and Z > z, "竖直圆柱非正尺寸")
        return md.Manifold.cylinder(Z-z, r, r, 64).translate((x, y, z))
    if op == "mesh":
        import numpy as np
        v, f = p
        vertices = np.array([_vec(row) for row in v], dtype="float64")
        _require(v and f and all(len(face) == 3 and all(type(i) is int and 0 <= i < len(v)
                    for i in face) for face in f), "三角面索引越界")
        faces = np.array(f, dtype="uint64")
        shape = md.Manifold(md.Mesh64(vertices, faces))
        if shape.volume() < 0:
            shape = md.Manifold(md.Mesh64(vertices, faces[:, ::-1].copy()))
        return shape
    raise ValueError(f"不支持的旧几何指令 {op}")


def _matches(box, other, msg, tolerance=1e-5):
    _require(len(box) == len(other) and all(math.isfinite(_number(b)) and abs(a-b) <= tolerance
             for a,b in zip(box, other)), f"{msg} 坐标不一致 {box} / {other}")


def _shapes(legacy, bounds, md):
    fields = ("source", "segments", "geometry", "approx")
    _fields(legacy, fields + ("volume_limits",), fields)
    limits = legacy.get("volume_limits", {})
    _require(isinstance(limits, dict) and set(limits) <= set(bounds), "体积复核清单有误")
    n = legacy["segments"]
    _require(type(n) is int and 3 <= n <= 4096 and set(legacy["geometry"]) == set(bounds),
             "旧几何清单或分段数不一致")
    _require(isinstance(legacy["approx"], dict) and set(legacy["approx"]) <= set(bounds) and
             all(isinstance(s, str) and s.strip() for s in [legacy["source"], *legacy["approx"].values()]),
             "旧检查的几何来源或近似说明有误")
    shapes = {}
    for name, row in legacy["geometry"].items():
        g = _build(row, n, md)
        volume = g.volume()
        _require(g.status() == md.Error.NoError and not g.is_empty() and math.isfinite(volume) and volume > 0,
                 f"旧几何无有效体 {name} {g.status()}")
        if name in limits:
            lo, hi = _vec(limits[name], 2)
            _require(0 <= lo <= volume <= hi, f"{name} 体积 {volume:g} 不在独立区间 [{lo:g}, {hi:g}] mm³")
        if name not in legacy["approx"]:
            _matches(bounds[name], g.bounding_box(), name)
        shapes[name] = g
    return shapes


def _volume(md, a, b):
    if not _overlap(a.bounding_box(), b.bounding_box()):
        return 0.
    common = a ^ b
    v = common.volume()
    _require(common.status() == md.Error.NoError and math.isfinite(v)
             and -LEGACY_MM3 <= v <= min(a.volume(), b.volume()) + LEGACY_MM3,
             f"旧算法布尔失败 {common.status()} {v}")
    return max(v, 0.)


def samples(task):
    return [task["distance"] * k / (task["count"]-1) for k in range(task["count"])]


def _mesh_check(task, shapes, md):
    poses = task["pose"]
    n = task["count"]-1
    positive = {}
    for a, others in task["pairs"].items():
        for b in others:
            fixed = shapes[b].translate(poses[b])
            values = []
            for k in range(n+1):
                v = _add(poses[a], tuple(x*k/n for x in task["delta"]))
                volume = _volume(md, shapes[a].translate(v), fixed)
                if volume > LEGACY_MM3:
                    values.append([k, volume])
            if values:
                positive[a,b] = values
    return positive


def _call(cli, out, label, model, commands=None):
    target = out/(label+".json")
    args = [str(cli), "run"]
    if commands is not None:
        req = out/(label+".input.json")
        _write(req, {"commands":commands})
        args += [str(req), "--in", str(model), "--results", "--timings"]
    else:
        args += [str(model)]
    start = time.monotonic()
    with (out/(label+".log")).open("xb") as log:
        r = subprocess.run(args+["--json-out",str(target)], cwd=out, stdout=log,
                           stderr=subprocess.STDOUT, check=False)
    print(label, round(time.monotonic()-start, 2), "s", flush=True)
    _require(r.returncode == 0 and target.exists(), f"SolidCraft 失败，见 {label}.log 与相应 JSON")
    result = _read(target)
    _require(not result.get("error"), f"SolidCraft {label} 错误 {result.get('error')}")
    if commands is not None:
        _require(len(result["results"]) == len(commands), "SolidCraft 回执不完整")
        for i, row in enumerate(result["results"]):
            _require(isinstance(row, dict) and not row.get("error"), f"SolidCraft 第 {i+1} 条出错")
    return result


def _native_bounds(data, boxes):
    _require(len(data["bodies"]) == data["body_count"] == len(boxes) and
             {b["name"] for b in data["bodies"]} == set(boxes), "实体清单与 .sc 不符")
    for b in data["bodies"]:
        _require(b["closed"] is True and _number(b["volume_mm3"], positive=True), "开口体或空实体")
        _matches(boxes[b["name"]], b["bbox"]["min"]+b["bbox"]["max"], b["name"])


def _transform(value, expect, label):
    t = value.get("transform")
    if t is None:
        _matches(ZERO, expect, label, EPS)
        return
    _require(len(t)==4 and all(len(x)==4 for x in t), "无效位姿")
    for i, col in enumerate(t):
        _matches([int(i==j) for j in range(4)] if i != 3 else [*expect, 1], col, label, EPS)


def _tree(tree, names, expected=None):
    # The engine currently supports independent, top-level, single-body occurrences.
    found = {}
    _require(not tree.get("pending_moves"), "存在未提交的移动")
    for c in tree["components"]:
        if c["id"] == 0:
            _require(not c["bodies"], "顶层有未归属的实体")
            continue
        _require(c["parent"] == 0 and len(c["bodies"]) == len(c["occurrences"]) == 1,
                 "需一件一体的独立顶级实例")
        n = c["bodies"][0]
        occ = c["occurrences"][0]
        _require(n not in found and occ["name"] == n+":1" and occ["id"] not in found.values()
                 and occ.get("parent") == 0, "实例与实体名不一一对应")
        _transform(occ, ZERO if expected is None else expected.get(n, ZERO), n)
        found[n] = occ["id"]
    _require(set(found) == set(names), "实例清单不完整")
    return found


def _program(tasks):
    commands, info = [], []
    def add(tag, command, **params):
        commands.append(dict(command=command, params=params))
        info.append(tag)
    add("start", "component.list", compact=True, bodies=True)
    add("static", "inspect.interference", budget_s=1200)
    for i, task in enumerate(tasks):
        delta = task["delta"]
        length = task["distance"]
        for part, others in task["pairs"].items():
            if others:
                add(("path", i, part), "inspect.sweep_clearance", occurrence=part+":1",
                    against=others, direction=[v/length for v in delta],
                    **{"from":0,"to":length,"step":length/(task["count"]-1)})
        for part in task["pairs"]:
            add(("move", i, part), "occurrence.move", occurrence=part+":1", space="world", translate=list(delta))
    add("end", "component.list", compact=True, bodies=True)
    return commands, info


def _interval_hits(q, a, task, native_bounds=None):
    others = task["pairs"][a]
    _require(q["steps"] == task["count"] and q["pairs_tested"] + q["pairs_culled"] == len(others)
             and 0 <= q["pairs_culled"] <= len(others)
             and q["pairs_tested"] <= q["measurements"] <= q["steps"]*q["pairs_tested"]
             and len(q["pairs"]) == q["pairs_tested"] and len({r["b"] for r in q["pairs"]}) == len(q["pairs"])
             and not any(q.get(k) for k in ("intended","not_checked","refinement_truncated","unchecked")),
             f"扫掠不完整 {a} {task['detail']['id']}")
    # Broad-phase candidates are a union of mesh and CAD envelopes. Trust a
    # native cull only if the native swept box itself proves separation.
    missing = set(others) - {r["b"] for r in q["pairs"]}
    if missing:
        _require(native_bounds is not None, "未提供剔除对象的原生边界")
        swept = _swept(native_bounds, task["pose"], a, task["delta"])
        for b in missing:
            _require(not _overlap(swept, _box(native_bounds, task["pose"], b)),
                     f"{task['detail']['id']} 原生包围盒交叠但缺测 {a} / {b}")
    hits = {}
    grid = samples(task)
    for r in q["pairs"]:
        _require(r["a"] == a and r["b"] in others and r["unchecked_steps"] == 0,
                 f"{a} 存在错配或未检查位置")
        indexes = set()
        for lo, hi in r["overlap_intervals"]:
            i = {k for k,x in enumerate(grid) if lo-EPS <= x <= hi+EPS}
            _require(i and -EPS <= lo <= hi <= task["distance"]+EPS, "无效命中区间")
            indexes.update(i)
        if r.get("first_contact") is not None:
            _require(indexes and abs(grid[min(indexes)]-_number(r["first_contact"])) <= EPS,
                     f"{a} 首次碰撞与区间不一致")
        if indexes:
            hits[a,r["b"]] = sorted(indexes)
    return hits


def _parse(results, info, tasks, names):
    _require(len(results) == len(info), "命令与回执数量不符")
    found = _tree(results[0], names)
    _require(found == _tree(results[-1], names), "末态实例标识变化")
    stat = results[1]
    _require(stat["checked"] == len(names) and stat["count"] == len(stat["interferences"]) and
             not any(stat.get(k) for k in ("unchecked","truncated","budget_exceeded","pairs_not_checked",
                                          "pairs_excluded","skipped_pairs","intended")), "初态有未检查实体对")
    pairs = {tuple(sorted((r["a"], r["b"]))) for r in stat["interferences"]}
    _require(len(pairs) == stat["count"] and all(a in names and b in names and a != b for a,b in pairs),
             "静态干涉回执与零件清单不匹配")
    intersecting = sum(all(min(a[i+3],b[i+3])-max(a[i],b[i]) > EPS for i in range(3))
                       for a,b in itertools.combinations(names.values(),2))
    _require(intersecting <= stat["pairs_candidate"] <= math.comb(len(names),2)
             and stat["pairs_candidate"] == stat["pairs_cleared"] + stat["pairs_intersected"]
             and stat["pairs_intersected"] >= stat["count"], "初态候选对数量或分类不完整")
    rows = [{} for _ in tasks]
    for tag, q in zip(info[2:-1], results[2:-1]):
        kind, i, part = tag
        task = tasks[i]
        if kind == "move":
            _require(q["occurrence"] == found[part] and not (q.get("reverted") or q.get("warning")
                     or q.get("pending")) and "transform" in q, f"移动未生效 {part}")
            _transform(q, _add(task["pose"][part], task["delta"]), part)
        else:
            rows[i].update(_interval_hits(q, part, task, names))
    return rows, stat


def compare(report, detail, native, mesh, approx):
    detail["contacts"] = []
    for key in sorted(set(native) | set(mesh)):
        first, second = native.get(key, []), mesh.get(key, [])
        detail["contacts"].append(dict(pair=key, native=first, legacy=second))
        part = " / ".join(key)
        difference = first != [r[0] for r in second]
        where = detail["id"]
        if first:
            code = "PATH_COLLISION"
            level = "error"
            if set(report["flexible"]).intersection(key):
                code, level = "FLEX_CONTACT", "review"
            issue(report, code, where, part, f"SolidCraft 相交样点 {first[0]}…{first[-1]}，共 {len(first)} 处",
                  "核对实际实体及运动。先解除阻挡，再把零件移出下一工位", level)
        if difference:
            issue(report, "ENGINE_DIFFERENCE", where, part,
                  f"SolidCraft {len(first)}，网格 {len(second)}；近似说明 " +
                  str([approx[n] for n in key if n in approx]),
                  "保留两侧记录，查几何、阈值及采样，不允许直接放行", "review")


def run(plan, model, legacy, out, cli=None, criteria=None, checkpoints=None):
    import manifold3d as md
    model, legacy, out = map(lambda p: Path(p).resolve(), (model, legacy, out))
    cli = cli or os.environ.get("SOLIDCRAFT_CLI") or shutil.which("solidcraft-cli")
    _require(cli and Path(cli).is_file(), "用 --cli 提供 SolidCraft CLI 路径")
    cli = Path(cli).resolve()
    _require(model.suffix.lower() == ".sc" and legacy.suffix.lower() == ".json", "需要 .sc 和独立几何 JSON")
    for item, name in [(model,"model_sha256"), (legacy,"legacy_sha256")]:
        _require(digest(item) == plan.get(name), f"{name} 不一致，须先复核源文件")
    report, tasks = _schedule(plan, criteria)
    _require(report["return_error_mm"] <= EPS, "末态未回零，先用 --plan-only 补全回程")
    out.mkdir(exist_ok=False, parents=True)
    version = subprocess.check_output([str(cli),"--version"], cwd=out, text=True).strip()
    report.update(method="dual", solidcraft=version, manifold=importlib.metadata.version("manifold3d"),
                  model_sha256=digest(model), legacy_sha256=digest(legacy), legacy_threshold_mm3=LEGACY_MM3)
    boxes = plan["bounds"]
    inventory = _call(cli, out, "inventory", model)
    _native_bounds(inventory, boxes)
    raw = _read(legacy)
    shapes = _shapes(raw, boxes, md)
    report["volume_mm3"] = {b["name"]: {"native": b["volume_mm3"], "mesh": shapes[b["name"]].volume()}
                            for b in inventory["bodies"]}
    for name, row in raw["geometry"].items():
        if row[0] == "mesh" and name not in raw.get("volume_limits", {}):
            issue(report, "MESH_VOLUME_UNKNOWN", "初态", name, "缺少网格独立体积区间",
                  "校验顶点顺序、三角面索引、相邻截面连接及独立体积估算", "review")
    # Enlarge the broad phase to cover both shapes, never substitute a narrower mesh envelope.
    merged = {}
    for n, shape in shapes.items():
        merged[n] = [(min if i<3 else max)(a,b) for i,(a,b) in enumerate(zip(boxes[n],shape.bounding_box()))]
    for task in tasks:
        for part in task["pairs"]:
            sweep = _swept(merged,task["pose"],part,task["delta"])
            task["pairs"][part] = [n for n in task["obstacles"] if _overlap(sweep,_box(merged,task["pose"],n))]
        row = task["detail"]
        new_count = sum(map(len,task["pairs"].values()))
        report["phases"][row["phase"]]["separated"] -= new_count-row["candidates"]
        row["candidates"] = new_count
        _refine(report, task, merged)
    report["sampling"]["positions"] = sum(t["count"] for t in tasks)
    commands, info = _program(tasks)
    report["legacy_approx"] = raw["approx"]
    report["pending"] = report["pending"] + ["离散采样不能排除样点间干涉。柔性、工具、极限尺寸和受力另核。"]
    legacy_static = {}
    for a,b in itertools.combinations(sorted(shapes),2):
        vol = _volume(md,shapes[a],shapes[b])
        if vol>LEGACY_MM3:
            legacy_static[a,b] = [[0,vol]]
    mesh_rows = []
    for task in tasks:
        mesh_rows.append(_mesh_check(task, shapes, md))
    _write(out/"legacy.json", [dict(id=t["detail"]["id"], values=[[a,b,v] for (a,b),v in m.items()])
                              for t,m in zip(tasks, mesh_rows)])
    print("Manifold3D", len(mesh_rows), "legs. Checking SolidCraft", len(commands), "commands", flush=True)
    if checkpoints is None:
        result = _call(cli, out, "motion", model, commands)
    else:
        from cycle_batches import run_blocks
        result, report["checkpoints"] = run_blocks(cli, model, out, commands, boxes, checkpoints, version)
    native, stat = _parse(result["results"], info, tasks, boxes)
    sweeps = [r for tag, r in zip(info, result["results"]) if tag[0] == "path"]
    report["receipts"] = dict(commands=len(commands), sweeps=len(sweeps),
                              placements=sum(tag[0] == "move" for tag in info),
                              measurements=sum(r["measurements"] for r in sweeps),
                              static_candidates=stat["pairs_candidate"],
                              motion_sha256=digest(out/"motion.json"))
    report["static"] = dict(id="static", bodies=len(boxes))
    compare(report, report["static"], {tuple(sorted((r["a"],r["b"]))):[0]
            for r in stat["interferences"]}, legacy_static, raw["approx"])
    for task, first, second in zip(tasks,native,mesh_rows):
        compare(report,task["detail"],first,second,raw["approx"])
    _require(digest(model)==plan["model_sha256"] and digest(legacy)==plan["legacy_sha256"], "执行期间源文件变化")
    return report
