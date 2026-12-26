"""Nominal assembly and service clearance checks. Lengths in mm, angles in degrees."""
import argparse
import json
import math
from itertools import combinations
from pathlib import Path

from assembly_checks import _names, _number


def positive(value):
    return _number(value, positive=True)


def nonnegative(value):
    if _number(value) < 0:
        raise ValueError("距离不能为负")
    return value


def count(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise ValueError("等分孔数须为 1…1000 的整数")
    return value


def interval(values):
    lo, hi = map(_number, values)
    if lo >= hi:
        raise ValueError("轴向区间须升序且非零")
    return lo, hi


def circle(y, pcd, n, angle):
    for i in range(count(n)):
        theta = math.radians(_number(angle) % 360 + 360 * i / n)
        yield y + pcd / 2 * math.cos(theta), pcd / 2 * math.sin(theta)


def _probe_frame(probe_axis, view_y, view_x):
    """Map modelspace to axial/transverse coordinates without changing the DXF."""
    if probe_axis not in ("x", "y"):
        raise ValueError("probe_axis 只支持 x 或 y")
    if (probe_axis == "x" and view_x is not None) or (probe_axis == "y" and view_y is not None):
        raise ValueError("横轴图请用 view_y，竖轴图请用 view_x，切换方向时需转换窗口")
    bounds = view_y if probe_axis == "x" else view_x
    return (0 if probe_axis == "x" else 1,
            interval(bounds) if bounds is not None else (-math.inf, math.inf))


def _probe_edges(msp, axial, window):
    """Read once per audit. Do not cache across edits to the drawing."""
    transverse = 1 - axial
    for e in msp.query("LINE LWPOLYLINE"):
        if e.dxf.invisible or e.dxf.layer not in msp.doc.layers:
            continue
        entity_layer = msp.doc.layers.get(e.dxf.layer)
        if entity_layer.is_off() or entity_layer.is_frozen():
            continue
        linetype = e.dxf.linetype.upper()
        if linetype == "BYLAYER":
            linetype = entity_layer.dxf.linetype.upper()
        if linetype != "CONTINUOUS":
            continue
        if e.dxftype() == "LINE":
            edges = [(e.dxf.start, e.dxf.end, 0)]
        else:
            pts = list(e.get_points("xyb"))
            edges = [(a, b, a[2]) for a, b in zip(pts, pts[1:] + (pts[:1] if e.closed else []))]
            if e.dxf.extrusion != (0, 0, 1):
                continue
        for a, b, bulge in edges:
            t = a[transverse]
            if bulge or abs(t-b[transverse]) > 1e-6 or not window[0] <= t <= window[1]:
                continue
            yield e.dxf.layer, min(a[axial], b[axial]), max(a[axial], b[axial]), float(t)


def _match_boss(edges, probe, seat, layer, window):
    s1, s2, center = map(_number, probe)
    if s1 == s2:
        raise ValueError("测量站不能重合")
    lo, hi = sorted((s1, s2))
    if not window[0] < center < window[1]:
        raise ValueError("测站中心不在视图中")
    offsets = {round(t-center, 6) for name, start, end, t in edges
               if (layer is None or name == layer) and start <= lo+1e-6 and end >= hi-1e-6}
    matches = [2*r for r in offsets if 2*r > seat+1e-6 and -r in offsets]
    return matches[0] if len(matches) == 1 else None


def measured_boss(msp, probe, seat=0, layer=None, view_y=None, *, probe_axis="x", view_x=None):
    """Measure symmetric edges. Use [x1,x2,y] by default, or [y1,y2,x] for axis y."""
    axial, window = _probe_frame(probe_axis, view_y, view_x)
    return _match_boss(_probe_edges(msp, axial, window), probe, seat, layer, window)


def pulley_blockers(wheel, centers, radius):
    """Fixed angular phase. Test each tool cylinder against annular bands minus holes."""
    start, stop = interval(wheel["sweep"])
    yc = _number(wheel["center"])
    hits = set()
    if not wheel["bands"]:
        raise ValueError("带轮需列出实体分段")
    for band in wheel["bands"]:
        a, b = interval(band["x"])
        inner, outer = interval(band["r"])
        nonnegative(inner)
        if min(stop, b) <= max(start, a):
            continue
        holes = []
        if "holes" in band:
            n, d, pcd, angle = band["holes"]
            holes = list(circle(yc, positive(pcd), n, angle))
            hr = positive(d)/2
            if pcd/2-hr <= inner or pcd/2+hr >= outer:
                raise ValueError("本模型只支持环带内完整减重孔")
        for index, (y, z) in enumerate(centers):
            r = math.hypot(y-yc, z)
            if r+radius <= inner or r-radius >= outer:
                continue
            if not any(math.hypot(y-u, z-v)+radius <= hr for u, v in holes):
                hits.add(index)
    return sorted(hits)


def spacer_gap(profile, origin, lip, bore):
    x = origin
    gaps = []
    for length, od in profile:
        end = x + positive(length)
        gap = (bore-positive(od))/2
        if max(x, lip[0]) < min(end, lip[1]):
            gaps.append(gap)
        x = end
    if origin > lip[0] or x < lip[1]:
        raise ValueError("隔套没有覆盖声明的挡油区间，请按实际重合区分段")
    return min(gaps)


def audit_space(spec, msp=None, parts=None):
    """Screen declared paths. No CAD edits, material assumptions or implicit exclusions."""
    if not isinstance(spec, dict) or not isinstance(spec.get("source"), str) or not spec["source"].strip():
        raise ValueError("space 需给出 source")
    groups = ("covers", "seals", "couplings", "spacers", "pullers", "rails", "pairs")
    unknown = set(spec) - set(groups) - {"source", "steps", "before", "pulley", "probe_axis", "view_y", "view_x",
                                       "cycle", "cycle_criteria"}
    if unknown:
        raise ValueError(f"未知检查组 {sorted(unknown)}")
    steps = _names(spec["steps"], "steps") if "steps" in spec else []
    issues, metrics, covers = [], {}, []
    used_probes = []
    wheel = spec.get("pulley")
    if "pulley" in spec and (not isinstance(wheel, dict) or not spec.get("covers")):
        raise ValueError("pulley 需提供端盖及带轮参数")
    if wheel is not None and wheel.get("face") not in ("L", "R"):
        raise ValueError("pulley.face 只支持 L/R")
    if msp is not None and (not spec.get("covers") or msp.doc.units != 4):
        raise ValueError("DXF 座径实测需提供 covers 和毫米单位的模型空间")
    axial, window = _probe_frame(spec.get("probe_axis", "x"), spec.get("view_y"), spec.get("view_x"))
    edges = tuple(_probe_edges(msp, axial, window)) if msp is not None else ()

    def issue(code, evidence, fix, level="error"):
        issues.append(dict(part=name, severity=level, code=code, location=group,
                           evidence=evidence, basis=spec["source"], suggestion=fix))

    def before(first, last):
        _names([first, last], "工步")
        if last in steps and first not in steps:
            return False
        if first not in steps or last not in steps:
            issue("ORDER_UNKNOWN", f"需核 {first} → {last}", "补充拆卸工步", "review")
            return None
        return steps.index(first) < steps.index(last)

    def compare(fields):
        if parts is None or "part" not in row:
            return
        ref = parts.get(row["part"])
        if ref is None:
            issue("PART_UNKNOWN", f"无接口 {row['part']}", "核对清单件号", "review")
            return
        for field, key in fields.items():
            if key not in ref:
                issue("PART_UNKNOWN", f"{row['part']} 缺 {key}", "补接口数据", "review")
            elif ref[key] != row[field]:
                issue("SPACE_CONFLICT", f"{name}.{field} 与 {row['part']}.{key} 不符", "对照实际图元和最新清单")

    def read_cover_boss(seat):
        if "probe" not in row:
            return None
        a, b, center = map(_number, row["probe"])
        position = (min(a, b), max(a, b), center)
        layer = row.get("layer")
        if layer is not None and (not isinstance(layer, str) or not layer.strip()):
            raise ValueError("layer 需为非空图层名")
        for previous, scope, owner in used_probes:
            if layer is not None and scope is not None and layer.casefold() != scope.casefold():
                continue
            if all(abs(s-t) <= 1e-6 for s, t in zip(position, previous)):
                issue("PROBE_REUSED", f"与 {owner} 重用同一对测站 {position}", "按端盖的实际位置重取两站，反向填写仍是原测站")
                return None
        used_probes.append((position, layer, name))
        return _match_boss(edges, row["probe"], seat, layer, window)

    def check_cover():
        compare({"pcd": "pcd", "seat": "seat", "od": "outside"})
        y, pcd = _number(row["center"]), positive(row["pcd"])
        face, cover = row["face"], positive(row["od"])
        if face not in ("L", "R"):
            raise ValueError("face 只支持 L/R")
        seat, hole = positive(row["seat"]), positive(row["hole"])
        points = list(circle(y, pcd, row["count"], row["angle"]))
        split = min(abs(z) for _, z in points)
        inner = (pcd-seat-hole)/2
        cover_wall = (cover-pcd-hole)/2
        out.update(split_center=split, inner_wall=inner, cover_wall=cover_wall)
        if min(inner, cover_wall) <= 0:
            issue("HOLE_BREAKOUT", f"端盖外缘 {cover_wall:g}，座孔侧 {inner:g}", "调整孔圈、端盖或座孔")
        if split <= hole/2:
            issue("SPLIT_HOLE", f"孔边到剖分面 {split-hole/2:g}", "转动首孔相位并复查所有孔")
        if len(points) > 1 and math.dist(points[0], points[1]) <= hole:
            issue("HOLE_PITCH", "同圈相邻孔未留材料", "复核孔数和分布圆")
        actual = read_cover_boss(seat) if msp is not None else row.get("measured_od")
        if actual is None:
            issue("BOSS_UNKNOWN", "未唯一识别座外缘", "核对两侧实边、单位及剖面，禁止用清单值回填", "review")
        else:
            actual = positive(actual)
            wall = (actual-pcd-hole)/2
            out.update(measured_od=actual, outer_wall=wall)
            target = positive(row["boss"])
            if abs(actual-target) > 1e-6:
                issue("BOSS_PCD" if abs(actual-pcd) <= 1e-6 else "BOSS_OD",
                      f"实测 Φ{actual:g}，座 Φ{target:g}，PCD Φ{pcd:g}", "重核箱座材料边界，与端盖分别量取")
            if wall <= 0:
                issue("BOSS_BREAKOUT", f"外侧余壁 {wall:g}", "调整座凸缘或孔圈，核实局部凸台")
        if "min_wall" in row:
            thin = min(inner, cover_wall, out.get("outer_wall", math.inf))
            if thin < nonnegative(row["min_wall"]):
                issue("THIN_WALL", f"最小余壁 {thin:g}", "按项目规定复核壁厚")
        tool = positive(row["tool_d"]) if "tool_d" in row else None
        covers.append((name, face, y, cover/2, points, tool))
        if tool is None:
            issue("TOOL_UNKNOWN", "缺直退包络直径", "给螺钉头和工具最大扫掠直径", "review")
        if wheel is not None and wheel["face"] == face and tool is not None:
            hits = pulley_blockers(wheel, points, tool/2)
            out["blocked_if_present"] = hits
            if "shank_d" in row:
                shank = positive(row["shank_d"])
                if shank > tool:
                    raise ValueError("直退包络须包含螺杆")
                out["shank_blocked"] = pulley_blockers(wheel, points, shank/2)
            if hits and before(wheel["remove"], row["remove"]) is False:
                issue("PULLEY_BLOCKS", f"带轮在位时阻挡孔位 {hits}", "先拆带轮或另证侧向取出路径")

    def check_seal():
        compare({"seal_x": "occupied", "lip_d": "d"})
        key, lip = interval(row["key_x"]), interval(row["seal_x"])
        shift = _number(row["travel"])
        if not shift:
            raise ValueError("油封退出行程不能为零")
        if "shaft_end" in row:
            end = _number(row["shaft_end"])
            if lip[0] <= end <= lip[1]:
                raise ValueError("轴端坐标不能落在油封内")
            margin = end-lip[1]-shift if end < lip[0] else lip[0]+shift-end
            out["exit_margin"] = margin
            if margin <= 0:
                issue("SEAL_TRAVEL", f"越过轴端后余量 {margin:g}", "复查退出方向与油封远端是否完全脱轴")
        else:
            issue("SEAL_END_UNKNOWN", "缺轴端坐标", "补 shaft_end，短行程不能证明脱轴", "review")
        rise = positive(row["key_height"])-positive(row["key_depth"])
        if rise <= 0:
            raise ValueError("平键高度应大于轴槽深度")
        top = positive(row["shaft_d"])/2 + rise
        gap = positive(row["lip_d"])/2-top
        out["radial_if_key_left"] = gap
        swept = (min(lip[0], lip[0]+shift), max(lip[1], lip[1]+shift))
        if gap <= 0 and max(key[0], swept[0]) < min(key[1], swept[1]):
            if before(row["remove_key"], row["remove"]) is False:
                issue("KEY_SEAL", f"留键时唇口径向余量 {gap:g}", "先取键，遮护键槽及锐边后退出")

    def check_coupling():
        length = positive(row["engagement"])
        shift = nonnegative(row["retreat"])
        if shift and before(row["separate"], row["remove"]) is not True:
            shift = 0
        out["margin"] = nonnegative(row["gap"])+shift-length
        if out["margin"] <= 0:
            issue("HUB_TRAVEL", f"脱轴后轴向净余 {out['margin']:g}", "先移开对侧，再另留拔具空间")

    def check_spacer():
        compare({"profile": "profile"})
        profile = row["profile"]
        if not isinstance(profile, list) or not profile:
            raise ValueError("缺隔套分段")
        args = (_number(row["start"]), interval(row["lip"]), positive(row["bore"]))
        out["radial"] = spacer_gap(profile, *args)
        out["reversed_radial"] = spacer_gap(profile[::-1], *args)
        if parts is not None and row.get("part") in parts:
            if parts[row["part"]]["length"] != sum(length for length, _ in profile):
                issue("SPACE_CONFLICT", "隔套分段长度之和与清单不符", "核对轴向起点和分段长度")
        if out["radial"] <= 0:
            issue("SPACER_LIP", f"隔套与挡油孔单边余量 {out['radial']:g}", "复核大小端方向及重叠区间")

    def check_puller():
        land = (positive(row["shoulder"])-positive(row["adjacent"]))/2
        out.update(land=land, radial=land-positive(row["bite"]),
                   axial=positive(row["space"])-positive(row["thickness"]))
        if min(out["radial"], out["axial"]) <= 0:
            issue("PULLER_FIT", f"刀口径向余 {out['radial']:g}，轴向余 {out['axial']:g}", "复核刀口、进入角、拉拔支点与行程")

    def check_rail():
        inward, outward = nonnegative(row["in"]), nonnegative(row["out"])
        total = positive(row["stroke"])
        out.update(required=inward+outward, margin=total-inward-outward)
        if out["margin"] < 0:
            issue("RAIL_STROKE", f"总行程余量 {out['margin']:g}", "核有效行程及两端止挡")
        if "origin" in row:
            pos = nonnegative(row["origin"])
            out.update(in_margin=pos-inward, out_margin=total-pos-outward)
            if min(out["in_margin"], out["out_margin"]) < 0:
                issue("RAIL_ORIGIN", f"内外余量 {out['in_margin']:g}、{out['out_margin']:g}", "调整名义安装点")
        else:
            issue("RAIL_ORIGIN_UNKNOWN", "只有总行程", "补名义点到内止挡的距离", "review")

    def check_pair():
        kind, volume = row["method"], nonnegative(row["volume"])
        if kind not in ("envelope", "mesh", "solid", "tooth", "elastic"):
            raise ValueError("未知交集方法")
        out.update(method=kind, volume=volume)
        if kind in ("solid", "tooth") and volume > 0:
            issue("PENETRATION", f"公共体积 {volume:g} mm³", "定位实体与相位，不因接触或配合标签直接豁免")
        elif kind in ("mesh", "envelope", "elastic") and volume > 0:
            issue("VERIFY_CONTACT", f"{kind} 重叠 {volume:g} mm³", "查解析实体、实际齿形相位或变形条件", "review")

    group, name = "steps", "装拆先后"
    if not isinstance(spec.get("before", []), list):
        raise ValueError("before 需为工序对列表")
    for edge in spec.get("before", []):
        first, last = _names(edge, "before")
        if before(first, last) is False:
            issue("SERVICE_ORDER", f"需先{first}后{last}", "核对实际遮挡和装拆顺序")
    checks = (check_cover, check_seal, check_coupling, check_spacer, check_puller, check_rail, check_pair)
    for group, check in zip(groups, checks):
        rows = spec.get(group, [])
        if not isinstance(rows, list):
            raise ValueError(f"{group} 需为列表")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{group} 需为对象列表")
            name = _names([row.get("id")], "id")[0]
            if name in metrics:
                raise ValueError(f"重复 id {name}")
            out = metrics[name] = {}
            try:
                check()
            except KeyError as exc:
                issue("SPACE_INCOMPLETE", f"缺字段 {exc.args[0]}", "补全参数和来源再复验", "review")
    cycle = None
    if "cycle_criteria" in spec and ("cycle" not in spec or not isinstance(spec["cycle_criteria"], dict)):
        raise ValueError("独立验收清单需与 cycle 一起提供")
    if "cycle" in spec:
        from assembly_cycle import audit_cycle
        cycle = audit_cycle(spec["cycle"], spec.get("cycle_criteria"))
        issues.extend(cycle.pop("issues"))
    if not metrics and not cycle:
        raise ValueError("空间清单为空")
    for (name, side, y, r, points, tool), (other, side2, u, r2, points2, tool2) in combinations(covers, 2):
        if side != side2:
            continue
        group = "covers"
        gap = abs(u-y)-r-r2
        metrics[name].setdefault("neighbors", {})[other] = gap
        if gap < 0:
            issue("COVER_CLASH", f"与 {other} 外缘净距 {gap:g}", "核对同端共面盖外径与轴距")
        for centers, diameter, offset, radius, label in (
                (points, tool, u, r2, name), (points2, tool2, y, r, other)):
            if diameter and min(math.hypot(a-offset,b) for a,b in centers) < radius+diameter/2:
                issue("TOOL_NEIGHBOR", f"{label} 的直退投影与相邻盖 {name}/{other} 相交",
                      "核轴向高度差、实际工具和顺序", "review")
    untested = [g for g in groups if not spec.get(g)] + ([] if wheel else ["pulley"])
    if (cycle is None or cycle["scope"] != "assembly" or
            any(i["code"] in ("SCOPE_MISMATCH", "SCOPE_INCOMPLETE") for i in issues)):
        untested.append("cycle")
        if steps or cycle is not None:
            group, name = "steps", "全机"
            issue("CYCLE_UNVERIFIED", "全机范围未获独立核对，未证明拆出、停放和装回路径",
                  "按实体清单提供 cycle，并独立运行双向实体复验", "review")
    # A space/cycle declaration never executes external programs or trusts an old result.
    untested.append("solid_motion")
    result = dict(status="blocked" if any(i["severity"] == "error" for i in issues) else "review",
                  formal_available=False, issues=issues, metrics=metrics, untested=untested)
    if cycle is not None:
        result["cycle"] = cycle
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--dxf", type=Path, help="read actual boss edges using cover probes")
    args = parser.parse_args()
    try:
        spec = json.loads(args.input.read_text(encoding="utf-8-sig"))
        msp = None
        if args.dxf:
            import ezdxf
            msp = ezdxf.readfile(args.dxf).modelspace()
        report = audit_space(spec, msp)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
