"""Check both directions of a service sequence, retaining all rigid placements (mm)."""
import argparse
import hashlib
import json
import math
from itertools import combinations
from pathlib import Path

from assembly_checks import _names, _number

ZERO = (0., 0., 0.)
EPS = 1e-7
AXES = {s + a: (i, sign) for i, a in enumerate("xyz") for s, sign in (("+", 1), ("-", -1))}


def _vec(row, length=3):
    if not isinstance(row, list) or len(row) != length:
        raise ValueError(f"需要 {length} 个坐标")
    return tuple(_number(x) for x in row)


def _require(ok, text):
    if not ok:
        raise ValueError(text)


def _fields(obj, allowed, required=()):
    _require(isinstance(obj, dict), "应为对象")
    extra, missing = set(obj) - set(allowed), set(required) - set(obj)
    _require(not (extra or missing), f"未知字段 {sorted(extra)}，缺少 {sorted(missing)}")


def _add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def _overlap(box, other):
    return all(box[i] <= other[i+3]+EPS and other[i] <= box[i+3]+EPS for i in range(3))


def _box(bounds, pose, name):
    return _add(bounds[name], pose[name]*2)


def _swept(bounds, pose, name, delta):
    a = _box(bounds, pose, name)
    return tuple(a[i] + min(0, delta[i]) for i in range(3)) + tuple(
        a[i+3] + max(0, delta[i]) for i in range(3))


def _refine(report, task, bounds):
    """Guard against stepping over an entire strict AABB overlap interval."""
    distance = task["distance"]
    axis = next(i for i, v in enumerate(task["delta"]) if v)
    sign = 1 if task["delta"][axis] > 0 else -1
    div = task["count"] - 1
    required = div
    for a, others in task["pairs"].items():
        u = _box(bounds, task["pose"], a)
        for b in others:
            v = _box(bounds, task["pose"], b)
            if any(min(u[j+3],v[j+3])-max(u[j],v[j]) <= EPS for j in range(3) if j != axis):
                continue
            lo,hi = sorted((sign*(v[axis]-u[axis+3]), sign*(v[axis+3]-u[axis])))
            span = min(distance,hi)-max(0.,lo)
            if span > EPS:
                required = max(required, math.ceil(2*distance/span))
    row = task["detail"]
    if required > 999:
        issue(report, "SAMPLE_GAP", row["id"], ", ".join(row["move"]),
              f"候选交叠区过窄，需要 {required+1} 个位置", "在危险区前后拆分工步再核")
    elif required > div:
        task["count"] = row["positions"] = required+1
        row.setdefault("original_positions", div+1)
        row["refined_step_mm"] = distance/required


def issue(report, code, at, who, evidence, fix, level="error"):
    report["issues"].append(dict(code=code, severity=level, location=at, part=who,
                                 evidence=evidence, suggestion=fix, basis=report["source"]))
    if level == "error":
        report["status"] = "blocked"


def _axial_gap(bounds, pose, a, b, axis):
    i, sign = AXES[axis]
    u, v = _box(bounds, pose, a), _box(bounds, pose, b)
    return u[i]-v[i+3] if sign > 0 else v[i]-u[i+3]


def _crosses_interface(bounds, last, now, a, b, axial):
    """A relative straight segment can cross the transverse footprint even with clear endpoints."""
    delta = tuple((now[a][j]-last[a][j])-(now[b][j]-last[b][j]) for j in range(3))
    u = _swept(bounds, last, a, delta)
    v = _box(bounds, last, b)
    return all(u[j] <= v[j+3]+EPS and v[j] <= u[j+3]+EPS for j in range(3) if j != axial)


def _criteria(report, spec, plan, phase_of, order, states, parts, bounds):
    """Independent acceptance manifest. No expectations are inferred from the proposed move list."""
    report["scope"] = "unverified"
    if spec is None:
        report["pending"] = report["pending"] + ["无独立覆盖清单，只能报告所列范围。"]
        return
    keys = "source scope inventory fixed flexible intact gates before".split()
    _fields(spec, keys+["members"], keys)
    _require(isinstance(spec["source"], str) and spec["source"].strip() and
             spec["scope"] in ("fixture", "assembly"), "独立验收清单需注明来源及范围")
    _require(all(isinstance(spec[k], list) for k in keys[2:]), "验收清单应逐项列出")
    report["criteria_source"] = spec["source"]
    report["scope"] = spec["scope"]
    for key, actual in (("inventory", bounds), ("fixed", plan["fixed"]),
                        ("flexible", plan.get("flexible", []))):
        expected = set(_names(spec[key], key)) if spec[key] else set()
        different = sorted(expected ^ set(actual))
        if different:
            issue(report, "SCOPE_MISMATCH", key, ", ".join(different), "实体或作业边界与独立清单不符", "核对明细和保留件")
    groups = lambda rows: sorted(sorted(_names(g, "分总成")) for g in rows)
    if groups(spec["intact"]) != groups(plan.get("intact", [])):
        issue(report, "SCOPE_MISMATCH", "intact", "分总成", "分总成划分变化", "核对可分件与保持件")
    required = spec.get("members", {})
    _require(isinstance(required, dict), "members 应按工步编号给出完整成员列表")
    for name, row in required.items():
        _names([name], "关键工步")
        expected = set(_names(row, "关键工步成员"))
        _require(expected <= set(spec["inventory"]), "关键工步引用清单以外的实体")
        actual = parts.get(name, set())
        if actual != expected or name not in order:
            issue(report, "STEP_MEMBERS", name, ", ".join(sorted(expected ^ actual)),
                  f"少 {sorted(expected-actual)}，多 {sorted(actual-expected)}", "按工艺清单核对实际随动件及手工作业成员")
    for phase in ("remove", "install"):
        covered = {n for k, row in required.items() if phase_of.get(k) == phase for n in row}
        unbound = set(spec["flexible"]) - covered
        if unbound:
            issue(report, "FLEX_SCOPE_UNVERIFIED", phase, ", ".join(sorted(unbound)),
                  "柔性件没有绑定到独立工序", "用 members 指定卸载与复装动作和各自成员", "review")
    for edge in spec["before"]:
        a,b = _names(edge, "独立工序约束")
        if a not in order or b not in order or order[a] >= order[b]:
            issue(report, "CYCLE_ORDER", b, a, "与验收清单不符", "复核遮挡、工具、施力及受力路径")
    if not spec["gates"] or not spec["before"]:
        issue(report, "SCOPE_INCOMPLETE", "验收清单", "范围", "缺少工序依赖或交接要求", "补核原始设计", "review")
    steps = {r["id"]: r for phase in ("remove", "install") for r in plan[phase]}
    sequence = list(steps)
    report["gates"] = []
    seen = set()
    for g in spec["gates"]:
        fields = "body past axis reserve exit turn lower seat".split()
        _fields(g, fields+["max_step"], fields)
        a,b,axis = (g[k] for k in fields[:3])
        stage = [g[k] for k in fields[4:]]
        _names(stage, "交接工步")
        _require(axis in AXES and _number(g["reserve"]) >= 0 and a != b, "验收交接条件有误")
        token = a,b,axis,*stage
        _require(token not in seen, "重复的验收交接条件")
        seen.add(token)
        if a not in bounds or b not in bounds or any(k not in order or a not in parts[k] or
                "move" not in steps[k] for k in stage):
            issue(report, "GATE_MISSING", str(stage), a, "缺实体或交接动作", "对照独立工序表")
            continue
        i, sign = AXES[axis]
        start, turn, lower, seat = stage
        if (not (order[start] < order[turn] < order[lower] < order[seat])
                or [phase_of[k] for k in stage] != ["remove","remove","install","install"]
                or steps[start]["by"][i]*sign <= 0 or steps[seat]["by"][i]*sign >= 0
                or steps[turn]["by"][i] or steps[lower]["by"][i]):
            issue(report, "GATE_ORDER", str(stage), a, "退出、转向、回落、装入的方向或先后不符", "核对真实动作")
        limit = _number(g["max_step"], positive=True) if "max_step" in g else None
        for k in (start,lower):
            if not any(c["at"] == k and c["body"] == a and c["past"] == b and c["axis"] == axis
                       and c["reserve"] >= g["reserve"] for c in plan["transfers"]):
                issue(report, "GATE_MISSING", k, a, "缺少交接规则或余量小于独立要求", "恢复交接条件")
        # Keep both directed gates open until the transverse footprints clear.
        # Also guard subsequent re-entry. Orthogonal motion makes each gap affine.
        tracks = {"remove": set(sequence[order[start]:order[turn]+1]),
                  "install": set(sequence[max(0,order[lower]-1):order[seat]])}
        limited = {turn, lower}
        for j in range(order[start]+1, order[seat]):
            key, last = sequence[j], sequence[j-1]
            if (a in parts[key]) == (b in parts[key]) or "move" not in steps[key]:
                continue
            if not _crosses_interface(bounds, states[last], states[key], a, b, i):
                continue
            tracks[phase_of[key]].update((last,key))
            # The departing member's transverse movements are regulated. A
            # distant obstacle moving in a separate bay is outside its gate.
            if not steps[key]["by"][i] and (a in parts[key] or
                    _axial_gap(bounds, states[key], a,b,axis) <= g["reserve"]+EPS):
                limited.add(key)
        for name in sorted(limited, key=order.get):
            if limit is not None and steps[name]["step"] > limit:
                issue(report, "SAMPLE_TOO_COARSE", name, a, f"要求步长不大于 {limit:g} mm", "按已知薄壁和危险行程加密")
        for track in tracks.values():
            positions = [(_axial_gap(bounds, states[k], a,b,axis), k) for k in track]
            if not positions:
                continue
            gap, key = min(positions)
            report["gates"].append(dict(body=a, past=b, at=key, minimum_mm=round(gap,9), reserve=g["reserve"]))
            if gap <= EPS or gap < g["reserve"]-EPS:
                issue(report, "GATE_CLEARANCE", key, a+"/"+b, f"交接过程中最小净距 {gap:g} mm", "在实际转向前后持续留足净距")


def _schedule(plan, criteria=None):
    """Validate against an independent inventory. Subsequent steps are diagnostic after a failure."""
    keys = "source units bounds fixed remove install before transfers".split()
    _fields(plan, keys + ["intact", "flexible", "model_sha256", "legacy_sha256", "pending"], keys)
    _require(plan["units"] == "mm" and isinstance(plan["source"], str) and plan["source"].strip(),
             "必须使用 mm 并注明来源")
    report = dict(source=plan["source"], status="review", formal_available=False, issues=[],
                  method="plan", phases={}, steps=[], checks=[], pending=plan.get("pending", []))
    for field in ("pending", "before", "transfers", "intact", "flexible", "remove", "install"):
        _require(isinstance(plan.get(field, []), list), f"{field} 应为列表")
    if report["pending"]:
        _names(report["pending"], "pending")
    _require(isinstance(plan["bounds"], dict) and len(plan["bounds"]) >= 2, "缺少独立实体清单")
    names = set(_names(list(plan["bounds"]), "实体名"))
    bounds = {k: _vec(box, 6) for k, box in plan["bounds"].items()}
    for name, box in bounds.items():
        _require(all(box[i] < box[i+3] for i in range(3)), f"{name} 包围盒有误")
    region = tuple(fn(b[i] for b in bounds.values()) for i, fn in enumerate([min]*3+[max]*3))
    fixed = set(_names(plan["fixed"], "保留件"))
    flex = set(_names(plan["flexible"], "柔性件")) if plan.get("flexible") else set()
    _require(not fixed & flex and fixed | flex <= names and names - fixed - flex, "保留/柔性件清单有误")
    pose = dict.fromkeys(sorted(names), ZERO)
    bundles, assigned = [], set()
    for group in plan.get("intact", []):
        group = set(_names(group, "保留分总成"))
        _require(len(group) > 1 and group <= names-fixed-flex-assigned, "保留分总成重名或成员有误")
        bundles.append(group)
        assigned |= group
    report.update(inventory=len(names), fixed=sorted(fixed), flexible=sorted(flex), intact=plan.get("intact", []))
    tasks, order, states, part_ops = [], {}, {}, {}
    absent = set()
    for phase in ("remove", "install"):
        rows = plan[phase]
        _require(isinstance(rows, list), f"{phase} 需要显式动作表")
        if not rows:
            issue(report, "CYCLE_MISSING", phase, "全部", "缺少整段工序", "独立列出装入和拆出")
        moved = set()
        counts = dict(operations=len(rows), translations=0, manual=0, screened=0, separated=0)
        report["phases"][phase] = counts
        for row in rows:
            _fields(row, ["id", "move", "by", "step", "hand", "reason"], ["id"])
            key = _names([row["id"]], "工步编号")[0]
            _require(key not in order, f"重复工步 {key}")
            order[key] = len(order)
            manual = "hand" in row
            _require(manual != ("move" in row), f"{key} 需明确平移或人工操作")
            parts = set(_names(row["hand" if manual else "move"], key))
            part_ops[key] = parts
            detail = dict(phase=phase, id=key, move=sorted(parts), held_out=sorted(absent))
            report["steps"].append(detail)
            if manual:
                _require(set(row) == {"id", "hand", "reason"} and parts <= flex and
                         isinstance(row["reason"], str) and row["reason"].strip(), f"{key} 只允许明确的柔性工序")
                if (phase == "remove" and parts & absent) or (phase == "install" and not parts <= absent):
                    raise ValueError(f"{key} 柔性件状态不一致")
                absent = absent | parts if phase == "remove" else absent - parts
                counts["manual"] += 1
                detail["unverified"] = row["reason"]
                states[key] = pose.copy()
                continue
            _require(set(row) == {"id", "move", "by", "step"} and parts <= names-fixed-flex,
                     f"{key} 未知件、移动了保留件或未给出位移/步长")
            for group in bundles:
                if group & parts and not group <= parts:
                    issue(report, "SPLIT_MODULE", key, str(sorted(group)), "分总成成员遗漏", "随动或拆前另行解锁")
            delta = _vec(row["by"])
            distance = math.hypot(*delta)
            _require(sum(x != 0 for x in delta) == 1 and distance > EPS, "只支持逐段正交直移")
            step = _number(row["step"], positive=True)
            _require(math.isfinite(distance / step), f"{key} 行程或步长超限")
            div = max(1, math.ceil(distance / step-1e-12))
            _require(div <= 999, f"{key} 超过 1000 个样点，需分段")
            obstacles = sorted(names - parts - absent)
            pairs = {}
            for part in sorted(parts):
                swept = _swept(bounds, pose, part, delta)
                pairs[part] = [n for n in obstacles if _overlap(swept, _box(bounds, pose, n))]
            possible = sum(map(len, pairs.values()))
            counts["screened"] += len(parts) * len(obstacles)
            counts["separated"] += len(parts) * len(obstacles) - possible
            counts["translations"] += 1
            detail.update(by=list(delta), positions=div+1, candidates=possible, against=len(obstacles))
            tasks.append(dict(detail=detail, pose=pose.copy(), pairs=pairs, obstacles=obstacles,
                              count=div+1, distance=distance, delta=delta))
            _refine(report, tasks[-1], bounds)
            for n in parts:
                pose[n] = _add(pose[n], delta)
            moved |= parts
            states[key] = pose.copy()
        missing = sorted(names - fixed - flex - moved)
        if missing:
            issue(report, "CYCLE_PART_MISSING", phase, ", ".join(missing), "工序未覆盖", "逐件核对明细表")
        if absent != (flex if phase == "remove" else set()):
            issue(report, "FLEX_MISSING", phase, "柔性件", "柔性/卸带步骤不全", "单列松带、张紧与手工验证")
        if phase == "remove":
            report["parking"] = pose.copy()
            for n in sorted(names - fixed - flex):
                if _overlap(region, _box(bounds, pose, n)):
                    issue(report, "STILL_IN_WORKSPACE", phase, n, "未离开原始装配的外包络", "补移出工位或分开验证")
            for a,b in combinations(sorted(names - fixed - flex), 2):
                if any({a,b} <= g for g in bundles):
                    continue
                if _overlap(_box(bounds, pose, a), _box(bounds, pose, b)):
                    issue(report, "PARKING_PROXIMITY", phase, a+"/"+b, "停放包络仍交叠，未证明已分离",
                          "核实停放实形与分总成边界", "review")
        else:
            report["return_error_mm"] = max(math.hypot(*v) for v in pose.values())
            for n, v in pose.items():
                if math.hypot(*v) > EPS:
                    issue(report, "NOT_RESTORED", phase, n, f"装回残余位移 {v} mm", "逐段核对回位，不能直接重置坐标")
    phase_of = {row["id"]: row["phase"] for row in report["steps"]}
    declared = set()
    for edge in plan["before"]:
        first, last = _names(edge, "工序依赖")
        if first in order and last in order and phase_of[first] == phase_of[last]:
            declared.add(phase_of[first])
        if first not in order or last not in order or order[first] >= order[last]:
            issue(report, "CYCLE_ORDER", last, first, "遗漏或倒序", f"须先 {first} 再 {last}")
    handoffs = set()
    sequence = list(order)
    for rule in plan["transfers"]:
        cols = "at body past axis reserve".split()
        _fields(rule, cols, cols)
        key, a, b, axis = (rule[k] for k in cols[:4])
        _require(all(isinstance(x, str) and x.strip() for x in (key,a,b,axis)), "交接点需命名")
        margin = _number(rule["reserve"])
        _require(a in names-flex and b in names-flex and a != b and axis in AXES and margin >= 0, "交接条件有误")
        if key not in states or a not in part_ops[key]:
            issue(report, "HANDOFF_MISSING", key, a, "缺少指定实体的交接动作", "检查工序与零件对应")
            continue
        handoffs.add(phase_of[key])
        gap = _axial_gap(bounds, states[key], a, b, axis)
        report["checks"].append(dict(rule, gap=round(gap, 9)))
        if gap <= EPS or gap < margin-EPS:
            issue(report, "HANDOFF_SHORT", key, a+"/"+b, f"{axis} 投影净距 {gap:g} mm，要求正间隙且 ≥ {margin:g}",
                  "按最凸轮缘、止口、键或螺钉端部检查。仅在工艺要求完全脱开时声明此条件")
        elif phase_of[key] == "remove":
            axis_id = AXES[axis][0]
            for j in range(order[key]+1,len(sequence)):
                step_key = sequence[j]
                if phase_of[step_key] != "remove":
                    break
                now = states[step_key]
                prior = states[sequence[j-1]]
                if not _crosses_interface(bounds, prior, now, a, b, axis_id):
                    continue
                current = min(_axial_gap(bounds, p, a, b, axis) for p in (prior,now))
                if current <= EPS or current < margin-EPS:
                    issue(report, "HANDOFF_LOST", step_key, a+"/"+b, f"交接期间净距回落到 {current:g} mm", "复核交接后的每个工步")
                    break
    for phase in ("remove", "install"):
        if (len(plan[phase]) > 1 and phase not in declared) or phase not in handoffs:
            issue(report, "CYCLE_INCOMPLETE", phase, "全机", "未声明该方向的工序依赖或交接位置",
                  "检查装入和拆出各自的前置工步、转向点与退出余量", "review")
    _criteria(report, criteria, plan, phase_of, order, states, part_ops, bounds)
    report["sampling"] = dict(legs=len(tasks), positions=sum(t["count"] for t in tasks),
                              meaning="逐工步名义采样位置数。含端点及共同运动的整组，非布尔运算次数。")
    return report, tasks


def audit_cycle(plan, criteria=None):
    report, _ = _schedule(plan, criteria)
    report["pending"] = report["pending"] + ["未运行实体检查，仅核工序和投影。"]
    return report


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("spec", type=Path)
    p.add_argument("--out", type=Path, required=True, help="new output directory")
    p.add_argument("--plan-only", action="store_true")
    p.add_argument("--model", type=Path)
    p.add_argument("--legacy", type=Path)
    p.add_argument("--cli", type=Path)
    p.add_argument("--checkpoints", type=Path, help="可信的独占分段目录，首跑须用新路径，中断时可复用")
    p.add_argument("--criteria", type=Path, help="independent inventory and handoffs")
    a = p.parse_args()
    try:
        plan = json.loads(a.spec.read_text(encoding="utf-8-sig"))
        receipt = digest(a.spec)
        criteria = None
        if a.criteria:
            criteria_receipt = digest(a.criteria)
            criteria = json.loads(a.criteria.read_text(encoding="utf-8-sig"))
            _require(isinstance(criteria,dict), "独立验收清单须为对象")
        if a.plan_only:
            _require(not (a.model or a.legacy or a.cli or a.checkpoints), "计划检查不接收模型或分段回执")
            r = audit_cycle(plan, criteria)
            a.out.mkdir(parents=True, exist_ok=False)
        else:
            _require(a.model and a.legacy, "双检必须提供 --model 与 --legacy，单查工序请用 --plan-only")
            from cycle_solids import run
            r = run(plan, a.model, a.legacy, a.out, a.cli, criteria, a.checkpoints)
        _require(digest(a.spec) == receipt, "执行期间工序表有变动")
        r["plan_sha256"] = receipt
        if a.criteria:
            _require(digest(a.criteria) == criteria_receipt, "执行期间独立验收清单有变动")
            r["criteria_sha256"] = criteria_receipt
        path = a.out/"report.json"
        path.write_text(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(r["status"], r["method"], path)
        return int(r["status"] == "blocked")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError) as err:
        p.error(str(err))


if __name__ == "__main__":
    raise SystemExit(main())
