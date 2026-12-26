# 在指定工步核对工具能否伸入和退出

从[双向装拆计划](assembly-cycle.md)取得每一步的真实位置。先问三个问题。操作时哪些零件已经移走？刀具、套筒或紧固件从哪一面进入？工作长度、最粗外径和随动行程分别有多大？尺寸由工具样本、用户或注明来源的试验条件给出。本命令没有默认试杆。仅运行装拆命令时，工具通道仍未检查。

## 先把工具与被拆件分开

- 工具在起始总装中被挡住，有可能是拆卸顺序不对。先保留此反例，再在明确的拆出、回装工步各算一次。不要在模型里临时删去障碍物。
- `home` 在初始状态测一根定长直圆柱。适合核地脚孔上方、穿装方向、直套筒入口。没有目标件时保留所有零件。如果测螺钉外侧的净空间，可以用 `target` 排除被操作件本身。
- `paired` 核单个刚性目标的两次轴向操作。起点在原位给出。逐步累积位移后，拆出取该步起始位，装入取该步结束位。圆柱从该处沿外向伸出，长度等于工具净长加该步的行程。两个方向分开计算。移动过的零件按其新位置继续作为障碍。只排除目标和当时已经手工卸下的柔性件。
- 把目标、轴向、拆出、装入与独立清单 `gates` 同一条记录的 `body`、`axis`、`exit`、`seat` 对齐。缺少这条记录或误选同向停放步时，成对试验会被拒绝。人工选工位时，尤其要区分从螺孔退出和搬往搁架这两个动作。
- 直杆包络为圆柱、运动沿同一根轴、周边件不随动时，这个长圆柱覆盖整段直移。分段套筒、折耳钳、回转扳手、斜向钩爪、拧紧力与手指操作空间另核。包络相交只能判定本次试验通道受阻。很粗的包络受阻时应按真实外形再算。相切不证明有正间隙。需要储备时按已知要求另算加粗试杆并记明依据。

## 输入与复算

在技能目录调用。算法依赖 [CadQuery/OCP](https://github.com/CadQuery/OCP) 的 OCCT 绑定，实测 Python 3.12 和 OCP 8.0.1.1。只有读 STEP 才加载该包。其余绘图功能依赖不变。

```text
python scripts/assembly_tools.py profile.json --plan cycle.json --criteria criteria.json --step model.step --index index.json --out tool-result.json
```

1. 使用同一套已核验的 mm 坐标。独立清单限定部件、分总成、方向、随动件与工序。先跑装拆计划，阻断项处理后才能测工具。原有实体装拆核验仍需运行。
2. STEP 必须按每个实例一个独立实体输出。在 `index.json` 中提供文件 SHA-256 字符串 `sha`，整数 `expected`、`received`，异常明细 `invalid`、`failed`（均须为空数组），及 `details` 数组。每个条目有唯一 `name`、`index`（STEP 读入后 OCCT 的 SOLID 遍历顺序，从 1 开始）、`ok: true` 与实测体积 `volume`（mm³）。对照物料清单确认归属。程序复核有效性、数量、体积和位置包围盒。仅凭这些量无法排除同体积同包围盒的错件。
3. `profile.json` 顶层填 `source`、`units`（mm）、`plan_sha256`、`criteria_sha256`、`step_sha256`、`index_sha256` 和非空数组 `checks`。例中数值仅演示输入格式。以原位外端面为起点，用世界坐标填 `origin`。轴向取 `+x`、`-x`、`+y`、`-y`、`+z`、`-z`。带目标的起点须位于该方向包围盒的最外端，中心及接合面须与实物图核对。程序无法从包围盒辨认内六角孔底或偏心工具位置。

```json
[
  {"id":"试验原位","kind":"home","axis":"-x","origin":[-41,0,0],"diameter":20,"reach":105,"target":"端盖螺钉"},
  {"id":"维护时","kind":"paired","axis":"-x","origin":[-41,0,0],"diameter":20,"reach":105,"target":"端盖螺钉","remove":"退螺钉","install":"装螺钉"}
]
```

在已核对版本的文件旁取得四个摘要，依次填入与文件对应的键。若文件变化，先复核工序、障碍物和端面，再更新摘要。

```text
python -c "import sys,pathlib,hashlib; [print(f,hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()) for f in sys.argv[1:]]" cycle.json criteria.json model.step index.json
```

输出使用新的文件名。逐条看 `stage`、`origin`、`length_mm`、`offsets`、`omit`、`blocked`。障碍中的 `from_mm` 是沿给定方向从当前试杆起点到共体近端的距离，`volume_mm3` 是试验圆柱与对应障碍的共体体积。轴向长度不能替代径向净距。进入工序前的原位试验与实际操作应分别统计。

退出码 1 表示至少一次试杆受阻，0 表示所列试验待复核，2 表示输入或运行问题。只检查所列目标，不推断工具种类或遗漏的操作。全部结果均保留 `formal_available=false`。
