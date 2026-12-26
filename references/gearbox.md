# 减速器零件与配合标注
在技能根目录运行以下命令。减速器扩展复用通用零件库的参数检查器，两个目录可分别查询。
```
python scripts/gearbox_library.py list
python scripts/gearbox_library.py search 轴承
python scripts/gearbox_library.py show keyed_joint
python scripts/gearbox_library.py check examples/gearbox-course.json
python tests/test_gearbox_extension.py
```
examples/gearbox-course.json 是反例，只借用字段结构。每个条目包含编号 id、数量 qty、用途来源 source、类别 category 和参数 p。可用 show 查字段和画法。先核实际零件、连接两侧、载荷方向、装配方式和待定数据，再运行 check。课程示例仅作输入格式演示，其选型不作为默认值。多组带轮应分组运行。
内外圈分别列轴颈与座孔，平键按轴槽和毂槽分列。仅校核示例采用的五个普通平键直径区段，其余区段须另查。未检查制造公差极限、所有剖面干涉和工艺可行性，不能代替正式审图。扩展与通用库并用。采用原库 part_library 的字段检查、查询和状态分层，绘图仍走 drawing_checks。
- [普通 V 带](https://qn1-next.xuetangonline.com/17572150395559.pdf) 见 GB/T 13575.1—2022 表 1、4、7、10、23、24。
- [普通平键](https://qr.csupress.com.cn/uploadFiles/101/2441/pdf/5-13%20%E9%94%AE%E7%9A%84%E5%8F%82%E6%95%B0%E8%A1%A8.pdf) 见中南大学出版社《附表 键》第 1 页。
- 装配按[装配图与装拆审查](assembly.md)，公差、寿命和外购件接口应结合每个项目核实。

## 装配顺序与拆卸检查

先读[装配图与装拆审查](assembly.md)。本模块只对明确关联的直轴、普通公制锁紧螺纹和油封跑道做一维审查。输入是零件与工序表，不从 DXF 猜零件或自动认定三维可拆。

```sh
python scripts/gearbox_library.py check examples/gearbox-course.json
python scripts/gearbox_library.py check examples/gearbox-course.json examples/gearbox-routes.json
python -m unittest discover -s tests -p "test_assembly_checks.py" -v
```

第一条保留旧输入，缺路径时返回 `course_review` 和 `PATH_MISSING`。第二条是**有意保留的失败样例**，两组锁紧螺母在装入、拆出时各报一次 `PASSAGE`，结果为 `course_blocked`，退出码 1。不能将其用作生产模板。第三条对照原图与假设改法，覆盖错误工序、错改轴径、工具不足和挡板顶死。

Python 仍调用 `check(obj)`。可将路径列表放入 `obj["assembly"]`，或用 CLI 最末一个文件单独传入，二选一。原有零件数据校验失败仍抛出异常。新增结构问题保留完整清单，调用方必须检查返回值，不能只等异常。

```python
report = gearbox_library.check(obj)
for issue in report["assembly"]["issues"]:
    print(issue["part"], issue["location"], issue["evidence"], issue["suggestion"])
if report["assembly"]["status"] == "blocked":
    raise ValueError("装配存在阻断，先改结构并复验")
```

`review` 仍需人工复核，`not_applicable` 表示未检查对应机构。所有结果的 `formal_available` 都为 false。CLI 返回 0 只说明所给数据未发现阻断，必须继续查 `pending` 与 `assembly.issues`。

### 清单和坐标

- 每一组 `axial_stack` 的 `ring`、`washer`、`nut` 依次填内径或螺纹公称直径、外径、轴向宽度。孔的极限偏差另列，不能把孔极限直接填成公称值。以固定支点中心为零，向外为正，`end` 到 `limit` 表示名义螺纹范围。
- 有独立圆柱退刀槽时在锁紧组填 `journal_end`，与 `end` 共用向外为正的坐标。前者为轴颈终点，后者为槽终点和名义螺纹起点。脚本核槽底轴段有无降径、退刀槽是否切入内圈支承、压环外端是否越槽。报告 `ring_overrun` 只表示超出名义螺纹起点的长度。无 `journal_end` 时不推定槽形。可填 `bore_delta` 为压环孔 [下偏差, 上偏差]。牙顶、圆角、实际牙尾及公差另核。
- 垫圈止动用 `locking="washer"`，旧清单含垫圈继续可用。自带止动用 `locking="integral"`，删除 `washer` 字段和相关工步，不能用零尺寸代替。定位记录同步更新 `method` 和 `locking`。原文字没有结构化锁紧方式时提示人工核对。
- 路径按 [gearbox-routes.json](../examples/gearbox-routes.json) 每组一条。`stack/shaft/seal` 引用同轴的锁紧组、阶梯轴和油封件号。`retention` 可关联轴向定位记录。入口 `entry` 填 left 或 right。`shaft_left` 是整轴左端，`bearing_x` 是该支点中心，两者与 `track/thread/occupied` 共用向右为正的坐标。`pitch` 取配对螺纹螺距，`source` 记录来源。轴段自左向右给长度与公称外径，螺纹段用公称大径。不要把新螺母配回旧光轴。
- `install` 与 `remove` 分别列 `steps`，一步一个唯一名称。锁紧局部使用“轴承、压环、垫圈（如有）、螺母、防松”。在拆出表里“防松”表示解除防松。“螺母”表示卸下。其余结构按真实遮挡追加 `before`，每项为必须先做和后做的两个动作。以外部依据列先后关系，不能从待测的步骤自动复制。
- 各阶段可分别填 `washer_pass`（有内舌时实际可通过直径），`tools`（工具及方向对应 [可用, 所需]，同单位），`passages`（工步对应 [最小有效孔径, 沿途最大外径]）。仅对需要自由通过的对象使用，压配和螺纹旋合不适用。轴上螺母通行按同端进退、无临时障碍的基本尺寸筛查，拆出路径变更、附加键和工具扫掠另核。
- 项目顶层可填 `plates` 列表。每个挡板写 `location/source/stickout/relief`。以被压面为零，轴端凸出为正，退入为负。平板让位为 0，结构未知省略 `relief`。不填列表表示未测，不能推定挡板已通过。

### 从接口表到整机空间

检查端盖与箱座、带轮与工具、键与油封、半联轴器退让、隔套反装、拉具、滑轨、三维交集时，按[空间复验](assembly-space.md)准备 `space`，在最终 DXF 上独立核座缘。未提供 `space` 的旧清单保留原检查范围。

### 改法如何复现

以下是保留原压环的最小反例对照，仅验证通径。不得据此替代增加退刀槽、加厚压环后的实际设计。仅在内存构造对照件，见 [test_assembly_checks.py](../tests/test_assembly_checks.py) 的 `candidate`。Ⅰ左把原 62×Φ35 拆成 44×Φ35 和 18×M40×1.5。Ⅲ右把原 48×Φ55 拆成 20×M60×2 和 28×Φ55。这里第一项为轴向长度。KMF 8、12 分别录入 `[40,58,11]`、`[60,80,12]`。两款均用三颗 M6 止动螺钉，产品表推荐每颗 8 N·m，分次轮流拧紧。这个数值仅适用于止动螺钉。螺母本体预紧、轴端强度、支承端面、制造公差及实际工具仍须另核。依据见[型号表与装拆说明](assembly.md#依据与适用边界)。
