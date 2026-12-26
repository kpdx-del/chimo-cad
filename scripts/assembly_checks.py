"""Read-only nominal checks for a straight axial locknut route (millimetres)."""
import math


def _number(x, *, positive=False):
    if type(x) not in (int, float) or not math.isfinite(x) or (positive and x <= 0):
        raise ValueError(f"无效尺寸 {x!r}")
    return x


def _names(items, label):
    if (not isinstance(items, list) or not items
            or any(not isinstance(i, str) or not i.strip() for i in items)
            or len(items) != len(set(items))):
        raise ValueError(f"{label} 需为非空、不重复的名称列表")
    return items


def _steps(route, washer, report):
    # Only mandatory interfaces are implicit. Other blockers must be declared.
    chain = ["轴承", "压环"] + (["垫圈"] if washer else []) + ["螺母", "防松"]
    chain_edges = list(zip(chain, chain[1:]))
    for phase, title in (("install", "装入"), ("remove", "拆出")):
        plan = route.get(phase)
        if plan is not None and not isinstance(plan, dict):
            raise ValueError(f"{phase} 需为工序对象")
        plan = plan or {}
        steps = _names(plan["steps"], phase) if plan.get("steps") else []
        if not steps:
            report("review", "SEQUENCE_MISSING", title, "无工序表", "分别列出装入及拆出动作")
        if "垫圈" in steps and not washer:
            report("error", "STALE_WASHER", title, "自带止动工序仍有止动垫圈", "对照明细修正工序")
        edges = chain_edges if phase == "install" else [(b, a) for a, b in chain_edges]
        extra = plan.get("before", [])
        if not isinstance(extra, list):
            raise ValueError(f"{phase}.before 需为先后关系数组")
        for edge in extra:
            if len(_names(edge, "before")) != 2:
                raise ValueError("before 每项须有两个动作")
        if not extra:
            report("review", "BLOCKERS_UNKNOWN", title, "只核固定件", "补盖、键、轮毂和箱体等遮挡关系")
        for a, b in edges + [tuple(pair) for pair in extra]:
            if steps and (a not in steps or b not in steps or steps.index(a) >= steps.index(b)):
                report("error", "ORDER", title, f"缺步骤或顺序错误，需先{a}后{b}", "核实遮挡与施力路径，再排工序")
        # Optional minimum apertures vs maximum obstacles for a given operation.
        # Never compare a designed press fit to a free-passage requirement.
        passages = plan.get("passages", {})
        if not isinstance(passages, dict):
            raise ValueError("passages 需为对象")
        for part, pair in passages.items():
            if (steps and part not in steps) or not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f"{part} 需对应本工序，给 [最小通径, 最大障碍外径]")
            bore, od = (_number(value, positive=True) for value in pair)
            if bore <= od:
                report("error", "PART_PASSAGE", title, f"{part} {bore} ≤ {od}", "自由穿越无保证，核公差或改工序")
        tools = plan.get("tools")
        if not tools:
            report("review", "TOOL_UNKNOWN", title, "未给工具及净空间", "核扳手摆角、止动螺钉、拉爪和轴向行程")
        elif not isinstance(tools, dict):
            raise ValueError("tools 需为工具名到 [可用, 所需] 的映射")
        else:
            for name, pair in tools.items():
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("工具空间须给 [可用, 所需]")
                available, required = _number(pair[0]), _number(pair[1], positive=True)
                if available < required:
                    report("error", "TOOL_SPACE", title, f"{name} {available} < {required}", "调整工位或提供拆装让位")


def _route(r, parts, stack, report):
    def params(key, category):
        name = r[key]
        row = parts.get(name) if isinstance(name, str) else None
        if not row or row["category"] != category:
            raise ValueError(f"{key} 缺少有效的 {category} 关联")
        return row["p"]

    _steps(r, bool(stack.get("washer")), report)
    if r.get("retention"):
        record = params("retention", "retention")
        if record.get("locking") is None:
            report("review", "LOCKING_UNCONFIRMED", r["retention"], "定位记录仅有文字", "核对螺纹型号和防松方式")
        elif record["locking"] != stack.get("locking", "washer"):
            report("error", "LOCKING_CONFLICT", r["retention"], "定位记录与锁紧件止动方式冲突", "同步定位记录与明细")
    shaft = params("shaft", "shaft_step")
    seal = params("seal", "radial_lip_seal")
    side = r["entry"]
    if side not in ("left", "right"):
        raise ValueError("entry 只能是 left 或 right")
    sign = -1 if side == "left" else 1
    origin = _number(r["bearing_x"])
    pitch = _number(r["pitch"], positive=True) if "pitch" in r else None
    major = _number(stack["nut"][0], positive=True)
    # GB/T 196 basic internal minor diameter; not a manufacturing limit.
    minor = major - 5 * math.sqrt(3) / 8 * pitch if pitch is not None else None
    if minor is None:
        report("review", "PATH_INCOMPLETE", side, "缺 pitch，无法算螺母小径", "查实公制螺距")
    elif minor <= 0:
        raise ValueError("螺纹基本小径无效")
    limits = sorted((origin + sign * stack["end"], origin + sign * stack["limit"]))
    if any(abs(a-b) > 1e-6 for a, b in zip(limits, seal["thread"])):
        report("error", "THREAD_POSITION", side, f"锁紧段 {limits} 和油封清单 {seal['thread']} 不符", "核对同轴、坐标原点与入口")
    start, end = limits
    lo, hi = seal["track"]
    if not (hi <= start if sign < 0 else lo >= end):
        report("error", "ENTRY_SIDE", side, f"跑道 {lo}…{hi} 未在螺纹入口外侧", "核实轴端与油封关联")
    x = _number(r["shaft_left"])
    spans = []
    for length, od in shaft["segments"]:
        spans.append((x, x + length, od))
        x += length
    bearing = parts[stack["bearing"]]["p"]
    half = bearing["width"] / 2
    if min(lo, start, origin-half) < spans[0][0] - 1e-6 or max(hi, end, origin+half) > x + 1e-6:
        raise ValueError("跑道、轴承或螺纹不在轴长范围内")
    for a, b, od in spans:
        for left, right, expected, tag in [
            (lo, hi, seal["d"], "油封跑道"), (start, end, major, "轴上螺纹"),
            (origin-half, origin+half, bearing["d"], "轴承轴颈"),
        ]:
            if min(b, right) - max(a, left) > 1e-6 and abs(od - expected) > 1e-6:
                report("error", "PROFILE_MISMATCH", tag, f"{a}…{b} 轴径 {od}，要求 {expected}", "同步轴段表、螺纹和油封，必要时拆分轴段")
    # Distances in this block start at the bearing centre and increase outward.
    # Only a declared cylindrical undercut is evaluated. No inferred groove.
    overrun = half + stack["ring"][2] - stack["end"]
    if "bore_delta" in stack:
        delta = stack["bore_delta"]
        if not isinstance(delta, list) or len(delta) != 2 or _number(delta[0]) > _number(delta[1]):
            raise ValueError("压环孔偏差按 [下偏差, 上偏差] 输入")
        if stack["ring"][0] + delta[0] < major:
            report("review", "RING_BORE", side, "压环最小孔低于螺纹公称大径", "用实际螺纹上限与最小孔核通行")
    if "journal_end" in stack:
        journal = _number(stack["journal_end"], positive=True)
        if not half <= journal < stack["end"] or overrun <= 0:
            report("error", "RELIEF_POSITION", side,
                   f"内圈面 {half:g}、轴颈终点 {journal:g}、螺纹起点 {stack['end']:g}、越槽 {overrun:g}",
                   "退刀槽不可切入承载轴颈，压环外端须越过退刀槽")
        else:
            for a, b, od in spans:
                u, v = sorted(((a-origin)*sign, (b-origin)*sign))
                in_journal = min(v, journal) - max(u, half) > 1e-6
                in_groove = min(v, stack["end"]) - max(u, journal) > 1e-6
                if ((in_journal and abs(od-bearing["d"]) > 1e-6)
                        or (in_groove and od >= min(bearing["d"], major))):
                    report("error", "RELIEF_PROFILE", side, f"{a:g}…{b:g} 轴径 Φ{od:g}",
                           "核对轴颈支承段与圆柱退刀槽分段，槽底须低于相邻名义外径")
    if stack["limit"] - half - stack["ring"][2] - stack.get("washer", [0, 0, 0])[2] - stack["nut"][2] <= 0:
        report("review", "THREAD_END", side, "螺纹外端无名义余长", "复核端部倒角与有效旋合牙数")
    # Exclude the mating thread. Do not treat it as an obstruction.
    path = ([(a, min(b, start), d) for a, b, d in spans if a < start - 1e-6] if sign < 0
            else [(max(a, end), b, d) for a, b, d in reversed(spans) if b > end + 1e-6])
    if not path:
        raise ValueError("缺少轴端至螺纹的光轴路径")
    a, b, obstacle = max(path, key=lambda span: span[2])
    where = f"{side} {a:g}…{b:g} mm"
    for phase, title in (("install", "装入"), ("remove", "拆出")):
        slot = r.get(phase) or {}
        clear = [] if minor is None else [minor]
        if stack.get("washer") and slot.get("washer_pass") is None:
            report("review", "TAB_UNKNOWN", title, "止动垫圈内舌通径未知", "查实物尺寸及对槽方式")
        if stack.get("washer") and slot.get("washer_pass") is not None:
            clear.append(_number(slot["washer_pass"], positive=True))
        if not clear:
            continue
        limit = min(clear)
        if limit <= obstacle:
            report("error", "PASSAGE", title + " " + where,
                   f"最小名义通径 {limit:.3f} ≤ 轴段 Φ{obstacle:g}，直径余量 {limit-obstacle:.3f} mm",
                   "调整螺纹、挡肩或锁紧方式，复查光轴和拆出路径")
    bore = None if minor is None else round(minor, 3)
    report("review", "LIMITS", where, f"螺母基本小径 {bore if bore is not None else '待核'}，螺纹公称大径 {major:g}",
           "复核内圈、压环及隔套最小孔对螺纹最大外径，另查完整牙、压紧面和退刀")
    return dict(entry=side, basic_minor=bore, path_max=obstacle, ring_overrun=round(overrun, 3),
                nominal_nut_margin=None if minor is None else round(minor-obstacle, 3))


def audit_assembly(parts, routes, plates=None):
    """One route per stack. No automatic inference of shaft identity from d."""
    if not isinstance(routes, list):
        raise ValueError("assembly 需为路径列表")
    issues, results, seen = [], {}, set()
    stacks = {k: v["p"] for k, v in parts.items() if v["category"] == "axial_stack"}
    for r in routes:
        if not isinstance(r, dict) or not isinstance(r.get("stack"), str):
            raise ValueError("装拆路径缺 stack")
        key = r["stack"]
        if key not in stacks or key in seen:
            raise ValueError(f"未登记或重复的锁紧组 {key}")
        seen.add(key)

        def report(severity, code, location, evidence, fix):
            issues.append(dict(part=key, severity=severity, code=code, location=location,
                               evidence=evidence, basis=r.get("source") or "来源缺失", suggestion=fix))

        if not isinstance(r.get("source"), str) or not r["source"].strip():
            report("review", "SOURCE_MISSING", key, "缺路径依据", "提供接口清单、剖视或产品图")
        try:
            results[key] = _route(r, parts, stacks[key], report)
        except KeyError as exc:
            report("review", "PATH_INCOMPLETE", key, f"缺 {exc.args[0]}", "补齐轴线、入口、坐标和螺距")
    for key in sorted(stacks.keys() - seen):
        issues.append(dict(part=key, severity="review", code="PATH_MISSING", location=key,
                           evidence="未关联轴端和油封", basis="清单缺装拆路径",
                           suggestion="提供 assembly，不能根据同径或排列顺序猜配对"))
    if plates is not None:
        if not isinstance(plates, list):
            raise ValueError("plates 需为挡板列表")
        for plate in plates:
            if not isinstance(plate, dict) or not plate.get("location") or not plate.get("source"):
                raise ValueError("挡板需注明位置及来源")
            height = _number(plate["stickout"])
            relief = plate.get("relief")
            if relief is not None and _number(relief) < 0:
                raise ValueError("挡板有效让位深度不能为负")
            blocked = relief is not None and relief <= height
            issues.append(dict(part="挡板", severity="error" if blocked else "review",
                               code="PLATE_BOTTOMS" if blocked else "PLATE_REVIEW",
                               location=plate["location"], basis=plate["source"],
                               evidence=f"轴端相对受压面凸出 {height}，让位 {relief if relief is not None else '未知'}",
                               suggestion="压紧前先碰轴端或无余量，调整端面或让位" if blocked else
                               "核挡板凹口直径、压紧环带、螺钉头和盖内净空"))
    status = "review" if issues else "not_applicable"
    if any(i["severity"] == "error" for i in issues):
        status = "blocked"
    return dict(status=status, routes=results, issues=issues, formal_available=False)
