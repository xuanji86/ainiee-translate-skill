# 对抗性审核（去 AI 味 / 抓误译的第二道工序）

润色 pass 只改「表达」，且同一个模型自己审自己漏得多：试点书实测 Sonnet 润色（改写率 5.6%）之后，人工逐句校
ch2–5 仍抓出 ~80 段问题——几乎全是词法/搭配层（非词、固定词取错义、习语直译、句子重心移位、「的」堆叠）和真误译
（`So?` 译成「是吗？」、`I've got her` 的 her 指船）。

本工序把**找问题**和**否决问题**拆给两个互不通气的 agent，主控只做机械闸门与写回：

| 角色 | 模型 | 读 | 写 | 激励 |
|---|---|---|---|---|
| **Blind Reader** | Opus | **只读中文**（`groups/blind_X.json`）+ 分类清单 + `EXAMPLES.md` + 红线 | `flags_X.jsonl` | **奖励召回**：读者读着绊一下就标；不看原文，不必给改法 |
| **Pair Reader** | Opus | 本组源文+现译、`rules_X.json`、前几段语境 | `read_X.jsonl`（**只写问题** + 一行结束行，`review coverage` 自检） | 只管漏译／增译／误译，不碰文风；引文必须原样。没有逐段 ok：那种台账会被脚本批量盖章，证明不了读过 |
| **Final Reader** | Codex | 写回后的定稿（`dual read-pack`） | `dual/read_cx-K.jsonl` → `findings_cx.jsonl` | 在定稿上独立对读找 A/B 类问题，再走 Challenger + 双判协商 |
| **Reviewer** | Opus | `review bundle --role reviewer` 拼的 1–3 个文件：本组源文+现译（段下挂盲读 flag 与对读问题）、分类清单、`rules_X.json`、红线/作者文风、前几段语境 | `findings_X.jsonl`（一次 Write，`review check` 自检） | **奖励召回**：每条 flag 对照源文判断；A/B 都写、C 只写 sev≥2、不写 D；用词病改词，句式病**整句重写**；每条引用源文证据 |
| **Challenger** | Opus（另一实例） | `challenge_X.jsonl` + 涉及段 + 红线 + `rules_X.json`/`EXAMPLES.md` + 盲读标记 | `verdicts_X.jsonl` | **奖励否决**：违反红线 / 引入新错 → reject；「原译没错」对 A 类总能用，对有 flag 的 B/C 不能用；可 amend |
| **Consistency auditor** | Opus ×1 | `review inventory` 生成的术语清单 | `findings_D.jsonl` | 只判「同一英文词该不该一个译法」 |
| **主控** | — | 全部产物 | `apply_X.json`、`review_X.md`、`review_log.jsonl` | `review pre/final` 闸门 → A/B `batch apply --source adversarial`，C/D 列给用户 |

试点书（ch2–5 人工校对做基准）：召回 71–75%（剔除答案泄露后）、Challenger 精度 87–91%，
且 Reviewer 报出而人工没改的段抽查 14/16 是人工漏掉的真问题。Challenger 否掉的典型：「护盾已落」（与「升起护盾」
成对）、「在 Hale **闻**来」（Korin 族靠嗅觉判人）、「失压体验」（作者冷幽默）——单 agent 审校会把这些改坏。

**盲读基准（v1.11，同书 ch6–10）**：用户在阅读器里逐句读出并亲手改过的 27 段，旧 Reviewer（带源文）覆盖 19 段，
只读中文的 Blind Reader 覆盖 24 段，且标的就是用户改的那句；仍漏的 3 段全是舰桥口令／技术动词。所以盲读放在 Reviewer 之前。

## 分级复核与 token 预算（v1.13，三部曲合集实测）

三部曲合集 71 组 × 三角色共 2250 万 subagent token（Reviewer 885 万 / Challenger 696 万 / Blind 541 万）。逐条统计
（`review stats`）：

| finding | 送 Challenger | 被否 | 否决率 |
|---|---|---|---|
| 有 Blind flag 佐证 | 5034 | 5 | **0.1%** |
| 无 flag（Reviewer 自己加的） | 2323 | 152 | 6.5%（C/sev1 达 22.6%） |

Blind flag 93% 被 Reviewer 落成 finding，69% 的 finding 来自 flag——**盲读是召回主力，别砍**；该省的是 Challenger
对「读者已绊过、Reviewer 又对着源文确认过」的条目的复核：两个互不通气的实例已经独立同意了。因此：

- `review segs --tier`：有 flag 且 severity < `--min-sev`（默认 3）的 finding 直接写 `verdicts_X.auto.jsonl`（accept），
  其余（无 flag、severity 3、`latin_change`、`redline_waiver`）+ 按 id 哈希抽的 `--sample`（默认 5%）写 `challenge_X.jsonl`
  给 Challenger。`review final` 先读 auto 再用真 verdict 覆盖。三部曲回放：7357 → **2745** 条送审（−63%），
  自动放行里历史上最多漏 5 条坏改动。
- 不加 `--tier`/`--mode` 时 `challenge_X.jsonl` = 全部 findings，行为同旧版。
- 前 3–5 组跑完就 `review stats`；某一格否决率 > 2% 就把它移回送审（调 `--min-sev` 或不用 `--tier`）。
- ⚠ 上表的 0.1% **不能**当作「有 flag 的条目没问题」的证据：同一协议禁止 Challenger 以第 1、4 问（原译没错／偏好）否决有 flag
  的条目，否决率低有一部分是规则造成的；它也不衡量 accept 的条目改法本身对不对。v1.16 的数据见下节，**新书默认用 `--mode slim`**。
- `review rules gN`：从 `glossary.locked.json` 与 `EXAMPLES.md` 抽出与本组源文相关的条目 → `rules_gN.json`，agent 读它而不是
  整份裁定文件。裁定文件越长越值：纯口味病例（无英文专名）总是保留，专名裁定只给出现它的组。
- 模型：Reviewer 用 Opus（Sonnet 召回明显低）；Challenger 只审无 flag 的少数条目后，每组负载约为原来的 1/3，可以并两组给一个实例。
  Blind Reader / Challenger 换小模型**未做基准**，要换先在人工校过的章节上 `benchmark/score`。
- 组大小：`--target 200`（v1.23，原 140）。小林丸号实测：每个角色开工先读的规则/词表/作者档案约 2 万 token，占审校总开销约四分之一；140→280 约省 12%，但 Reviewer 一次要写的整句重写翻倍、后半段易漏，所以折中取 200（组数少约三成）。别再往上加。

## 精简协议（v1.16，一本试点书 1960 段 / 16 组实测）

按 v1.13 协议跑了 g1–g4 后精简，后 12 组按精简版跑完：

| 观察 | 数据 | 改动 |
|---|---|---|
| C/D 类 severity 1 默认不采用，却占 Reviewer 产出近三成 | g1–g4 共 472 条 finding，C/D sev1 **137 条（29%）** | Reviewer 只写 C sev≥2，不写 D（全书一致性审负责），`review check` 拦 C sev1 |
| 盲读 sev1 取消（v1.25） | 归乡 618 条 sev1 只有 20 条落成修改（sev2 756→663、sev3 70→64） | 盲读只标 sev2/3；`review hints` 把 sev1 拒进 `rejected_flags_X.jsonl` |
| 有 flag 的 A/B 免审会把错的改法写进书里 | g1–g2 有 flag 的 A/B 送审 **42 条，12 条被 amend**（问题是真的，改法本身有错）；按 `--tier` 它们会原样自动写回 | `--mode slim`：A/B 全部送审 |
| 有 flag 的 C 送审意义不大（v1.16 判断，v1.23 撤回） | 全自动流程里没人看过目表：小林丸号 703 条有 flag 的 C 未经复核进书，Codex 独立复核后有 318 条不同意原样保留 | v1.23：C 一律送审 |
| 全书否决率 | 有 flag **0.9%**（661 条中 6），无 flag **46.1%**（152 条中 70）；无 flag 的 A sev1 82%、B sev1 83% | 无 flag 条目照旧必审 |
| Challenger 对有 flag 的 A 类只能「核改法」不能「核问题」 | 盲读看不到原文，读着别扭 ≠ 误译成立 | 有 flag 的 **A 类**也可以以「原译没错」否决；B/C 仍只能以红线／引入新错否决 |
| 分批派发空等 | 按波次等最慢的那个，约 **25%** 的时间在空等 | 滚动派发：保持 ~5 个在跑，完成一个补一个，一组落地就推进该组下一步 |
| Reviewer 写 builder 脚本 | 每组一个 `build_findings_gN.py`，断言逻辑与闸门重复且常写错 | Reviewer 直接写 JSONL，跑只读的 `review check <cache> gN`（同一套 `check()`/`Rules`）直到 OK |

`review segs --mode slim` 的分配（`needs_challenge(mode="slim")`）：

| finding | 去向 |
|---|---|
| `redline_waiver` / 删了词汇表定稿词的 A 类（`_force_challenge`） | 送审（waiver） |
| `latin_change` | 送审（latin），A 类过关后仍转人工 |
| A / B（有无 flag 都一样） | **送审**（ab） |
| C / D（有无 flag 都一样） | **送审**（c），过关后进过目表 |

旧的 `--tier`（v1.13）保留为选项，适合 Challenger 预算很紧、又能接受「有 flag 的 A/B 改法不复核」的场合。

**审前先定政策**：全书性的译法选择（种族名音译与否、集体智慧体的代词、军衔体系、外语短句）必须在审校开工前定完，
见 `book_bible_template.md` §5。审完再定 = 再派一轮 agent 全书返工；能用正则落实的一律交给机械脚本，不要让 Reviewer 逐组发现。

**红线豁免**：红线条目写成 `{"re": "上校|舰长|中校", "waivable": true}` 时，finding 带 `"redline_waiver": "源文 Lieutenant Commander，现译中校"`
可以改它；这种 finding 永远送 Challenger，不会自动放行。三部曲里正确的军衔修正全被「改动即拒」拦下，只能主控强写。

## 缺陷分类与 finding 格式

分类 A 误译 / B 目标语硬伤 / C 翻译腔 / D 跨段不一致 / E 红线（禁区），十二条 AI 味清单，全在
[`review_taxonomy.md`](review_taxonomy.md)。finding 一行一条 JSONL：

```json
{"id":"g1-017","text_index":452,"category":"B","severity":2,
 "offending":"当即拍了主意","source_evidence":"made a snap decision",
 "proposed":"当机立断","reason":"「拍主意」不成词","confidence":0.9}
```

- `offending` 必须在该段现译里**恰好出现一次**；`proposed` 只替换它。整段重写一律拒。
- `proposed` 不得增删 `<i>/<b>`；不得改动任何拉丁字母 token——A 类补回漏译专名除外，需 `"latin_change":true`，且**转人工**不自动应用。
- `severity`：3 意思错/读不通，2 明显别扭，1 可改可不改。

verdict：`{"id":…,"verdict":"accept|reject|amend","amended":"…","category":"C","severity":1,"reason":"…"}`。
- `verdict` 只认 `accept` / `reject` / `amend`（大小写、首尾空白不计）；其它取值（`rejected`、`否决`…）和缺非空 `amended` 的
  `amend` 一律拒收（`bad_verdict:<原值>`），不写回。
- 改类、改严重度用字段 `category`（A–D）/ `severity`（1–3），优先于 reason；取值非法同样 `bad_verdict` 拒收。
  没有字段时才从 reason 里认「降为 C」「severity 2 改为 1」之类，且**只许降级**：自由文本不能把 C/D 改成 A/B
  （「不应改为 A，维持 C」会被正则误读）。要把 C 升成 A/B 必须写 `category` 字段。
- `final` / `merge` / `pick` 走同一个 `resolve()`：被拒、缺 verdict、amend 过闸失败的条目不会出现在过目表或 `apply_pick.json`。

## 目录（默认 `<PROJ>/work/review/`）

```
review/
  config.json          项目规则（见下）；没有也能跑（只用词汇表 dst 当定稿术语）
  groups/grp_X_src.json  batch split --stage review 的产物（含 translated_text）+ grp_X_ctx.json
  findings_X.jsonl     Reviewer 产出 → findings_X.pre.jsonl（过闸门）/ rejected_X.jsonl
                       （pre 写闸门拒收；final 追加 Challenger 否决等，重跑 final 只替换自己那部分，不重复累加）
  challenge_X.jsonl    送 Challenger 的 findings（--mode slim / --tier 时只是一部分）；segs_X.json 为其涉及的段
  verdicts_X.auto.jsonl  自动放行的 accept（slim：有 flag 的 C/D；tier：有 flag 的低严重度；final 时被真 verdict 覆盖）
  verdicts_X.jsonl     Challenger 产出
  rules_X.json         本组相关的词汇表条目 + 裁定条目（review rules）
  stats.md             各工序产出率（review stats）
  apply_X.json(+.meta) A/B 类，直接喂 batch apply（保状态、记 provenance）；review_X.md / review_ALL.md 给用户过目
  inventory.json       术语清单（Consistency auditor 的唯一输入）
  benchmark.json / scores.md   基准与打分（只在有人工校对过的章节上做）
  review_log.jsonl     留痕：哪个 agent、什么模型、哪份文件、应用了哪些 id
```

### config.json

```json
{"redline": ["Korin|科林", "</i> 号", "上校|舰长|中校|指挥官", "隐形|遁形"],
 "settled": ["Highmark 平原", "鉴证", "突击队"],
 "glossary_settled": true,
 "forbid": "[「」\"]",
 "term_only": [["Mara 舰长", "Mara 上校"], ["遁形", "隐形"]],
 "norm": [["舰长|上校", "⟨R1⟩"]],
 "leak_files": ["EXAMPLES.md"]}
```

- `redline`：**改动即拒，提及允许**——`offending` 与 `proposed` 里各正则命中的多重集必须相同（比的是整段命中，正则里带捕获组也一样）。放用户裁定过的
  「看似不一致其实故意」的写法（并存的英/中译名、军衔写法、舰名带号…）。第一版用「提及即拒」误杀了
  `竖发→刺猬似短发`（子串里带着没动的「安全官」），别走回头路。
- `settled`：定稿术语，**只许加不许删**——改向定稿是对的（数据恢复队→组），从 offending 里删掉不行。
  `glossary_settled`（默认 true）把词汇表所有 `dst` 也当定稿术语；`dst` 写成 `飞艇/飞船` 多译法时每个译法各算一个定稿词。
  按出现次数计：`offending` 里出现两次的定稿词，`proposed` 里只剩一次也算删。两条放行规则（v1.16）：
  1. 换成**包含原词的更长定稿词**不算删除（`医生→首席医生`、`翠鸟号→翠鸟号舰长`）；定稿词按长度优先匹配。
  2. 词汇表 `dst` 常是脱离语境的短词，它本身就可能是误译（`Doctor→医生` 撞上 `chief medical officer`；泛指的
     `an admiral` 被译成军衔「上将」）。**A 类** finding 可以删掉**只来自词汇表**的定稿词（`config.json` 的 `settled` 仍是硬约束），
     这种条目带 `_settled_override` 且**永远送 Challenger**。试点书里 `首先是医生→首先是首席医疗官`、`上将的访问码→将官的访问码`
     原先都被 `E_settled_removed` 误拦，只能主控强写。
  B/C 类改掉语境依赖的词条（`crew` 舰上「船员」/站上「站上人员」）仍会被拒，看 `rejected_X.jsonl` 里的 `E_settled_removed` 手工放行。
- `forbid`：不得**新增**的字符（默认「」和 ASCII 引号）——`offending` 里原本就有的可以留，`proposed` 里多出来的才拒 `forbid_char`。`soft_block`：不得新增的 audit 软问题（默认半角标点/「」/…）。
- `term_only` / `norm`：只给 `benchmark` 用——人工校对期间顺手做的批量定名替换（舰长→上校）不算「实质修改」，
  两边文本套同一映射后相同就剔出分母。
- `leak_files`：项目里收录了本书病例的清单文件；`score` 会把旧译含这些病例的段标为「答案泄露」另算一行。

## 流程

`<PFX>` = `PYTHONPATH="$SKILL_DIR/scripts" "$AINIEE_PY"`；`<PROJ>` 项目目录；`REV=<PROJ>/work/review`。

```bash
# 0. 切组：已译/已润色段都审；--range 限定章节；--prefix 让组名区分（g=真审核，b=基准）
<PFX> -m ainiee_translate.batch split <PROJ>/work/cache.json --stage review --range 438-719 \
      --target 200 --prefix g --out-dir $REV/groups --context 3
# 0.2 每组相关的词汇表/裁定切片（agent 读 rules_gN.json）
<PFX> -m ainiee_translate.review rules <PROJ>/work/cache.json g1 g2
# 0.5 盲读：去掉源文，每组一个 Blind Reader（Opus 并发）→ flags_gN.jsonl；校验并挂回源文 → hints_gN.json
<PFX> -m ainiee_translate.review blind <PROJ>/work/cache.json g1 g2
# 0.6 对读：先出待读清单 groups/read_gN.json（首轮全组；之后只含现文还没读过、或报过问题的段，记在 <review 根>/read_ok.json）
<PFX> -m ainiee_translate.review coverage <PROJ>/work/cache.json g1 g2 --todo
#     每组一个 Pair Reader（Opus，可与盲读并行；清单为空的组不派）→ read_gN.jsonl；只写问题 + 结束行；核对有结束行、引文原样 → pairs_gN.json + coverage.json
# 1. 每组一个 Reviewer（Opus，滚动派发；prompt 见 review_prompts.md）。第 0 步自己跑 bundle：内部先 hints（flags_gN → hints_gN.json）
#    + coverage gN（read_gN → pairs_gN.json，没写完或引文不对打 WARN；加 --strict 则缺产物时打印 MISSING 并拒绝），再拼成 1–3 个 bundle_reviewer_gN*.md；一轮读完、一次写完、check 到 OK：
<PFX> -m ainiee_translate.review bundle <PROJ>/work/cache.json g1 --role reviewer
<PFX> -m ainiee_translate.review check <PROJ>/work/cache.json g1          # exit 1 = 有错，逐行列出
<PFX> -m ainiee_translate.review log <PROJ>/work/cache.json --stage reviewer --group g1 --model claude-opus-5 --agent rev-g1 --file $REV/findings_g1.jsonl
# 2. 每组一个 Challenger（该组 Reviewer 落地就派，不等别组）。第 0 步 bundle 内部跑预闸门 pre + segs --mode slim
#    （→ findings_gN.pre.jsonl / challenge_gN.jsonl / segs_gN.json；没有要审的打印 NOTHING_TO_CHALLENGE），产出后 check --verdicts 到 OK：
<PFX> -m ainiee_translate.review bundle <PROJ>/work/cache.json g1 --role challenger
<PFX> -m ainiee_translate.review check <PROJ>/work/cache.json g1 --verdicts
# 2.9 各组产物是否真的齐（盲读/对读/findings/verdicts，D = Consistency）；退出码 1 就按列出的角色补派，不进 final：
<PFX> -m ainiee_translate.review artifacts <PROJ>/work/cache.json g1 g2 D
# 3. 全部 Reviewer 落地后一个 Consistency auditor，第 0 步：
<PFX> -m ainiee_translate.review inventory <PROJ>/work/cache.json --range 438-719      # → inventory.json
#    前几组落地后：<PFX> -m ainiee_translate.review stats <PROJ>/work/cache.json g1 g2 …   # → stats.md，看分级是否安全
# 4. 终闸门：合并 verdicts → apply_X.json（A/B）+ review_X.md（C/D）
<PFX> -m ainiee_translate.review pre   <PROJ>/work/cache.json $REV/findings_D.jsonl
<PFX> -m ainiee_translate.review final <PROJ>/work/cache.json g1 g2 D
# 5. 写回 A/B（只有主控写 cache）、复核、导出
<PFX> -m ainiee_translate.batch apply <PROJ>/work/cache.json $REV/apply_g1.json $REV/apply_g2.json --source adversarial
<PFX> -m ainiee_translate.review log <PROJ>/work/cache.json --stage apply --group g1 --file $REV/apply_g1.meta.json
<PFX> -m ainiee_translate.verify <PROJ>/work/cache.json <PROJ>/work/glossary.locked.json
<PFX> -m ainiee_translate.audit  <PROJ>/work/cache.json      # 含 same_source_diff：原文相同（≥40 字）的段译文不一致，各组各改各的会造成
# 5.5 有 Codex 时：定稿独立对读（命令见 dual_review.md「定稿对读」）→ findings_cx → Challenger → 双判协商 → 写回
# 6. C/D 合并成一张表给用户；用户点名的 id（或 --min-sev N --exclude …）用 pick 生成 apply 文件再 batch apply
<PFX> -m ainiee_translate.review merge <PROJ>/work/cache.json g1 g2 D            # → review_ALL.md
<PFX> -m ainiee_translate.review pick  <PROJ>/work/cache.json g1 g2 D --ids g1-012 g1-043 D-001   # → apply_pick.json
<PFX> -m ainiee_translate.batch apply <PROJ>/work/cache.json $REV/apply_pick.json --source user
# 7. pick / 外部审（Codex）写回之后再跑一次 audit：same_source_diff 必须为 0。逐组列出的不同写法选定一版，
#    batch apply --source editor 写到该组每个段号（ENT：时间地点行 5 处 5 种写法、节选与正文同段两种译法）
<PFX> -m ainiee_translate.audit  <PROJ>/work/cache.json
```

闸门顺序（`review pre` 逐条）：必填字段 → 字段类型（`id` 字符串/整数，`offending`/`proposed` 字符串，否则 `bad_type`）→
类别 ∈ A–D → `severity` 缺省或整数 1/2/3（否则 `bad_severity`）→ `offending` 恰好一次 → 红线/定稿/禁字 →
改法已在原文里（`already_there`）或会在《》里再套《》（`nested_title`）→
`<i>/<b>` 成对且不交叉（`audit.lint_pair`）→ 不新增 `soft_block` 软问题 → 拉丁 token 多重集不变（除 A+`latin_change` → 转人工）。
跨条目两条：同一文件里重复的 `id`，后出现的拒 `duplicate_id`（否则 `final` 按 id 取数时会悄悄丢一条）；
`flags` 只保留 `flags_X.jsonl` 里存在、且 `text_index` 与该 finding **同段**的 flag，其余清掉并记在 `_flags_dropped`
（没有 flags 文件就全清）——`segs --mode slim/tier` 靠 `flags` 决定谁免复核，引用别段或不存在的 flag 不能算佐证。
组名取文件名里 `findings_` 之后的整段（`findings_codex-1.jsonl` → `codex-1`），可带 `-`/`_`。
`review final`：reject / 非法 verdict 丢弃；amend 用 `amended` 重过闸门；同一段多条按顺序叠加到同一份文本再查一次标记，叠不上的打印出来并记 `apply_conflict:<原因>`。
`apply_X.json` 给整段译文，逐条改法在 `apply_X.meta.json`（`_patches`），两个文件要放在一起：`batch apply` 按条重放，
所以几个组（如 gN 与 D）改到同一段时，一次写回或分几次写回都会叠加，不会互相覆盖。叠不上的逐条列为 rejected、退出码 1：
`patch_not_found`（原文片段已不在）、`patch_ambiguous(n)`（出现多次）、`nested_title`；改法已在文中的列为 `unchanged … already_there`，不算错。
重跑已写回过的文件会把写过的条目报成 `patch_not_found`，文本不变。手改过 `apply_X.json` 某段的整段译文，该段就按整段写；它若与别的文件撞段则整批拒收。
从没送审的组（无 `challenge_X` / `verdicts_X` / `verdicts_X.auto` 文件，如 D）全部进过目表，**一条也不自动写回**；
送审了但 `verdicts_X.jsonl` 没落地 → 送审条目按 `challenger:no_verdict` 拒收（打 WARNING），verdicts 到了再跑 `final`。
有 `dual/state_X.json` 而没有 `verdicts_X.dual.jsonl`（协商没做完）→ `final` / `merge` / `pick` 直接报错退出，不会退回单方 verdicts。
`pick` 在当前 cache 文本上对每条重跑整套闸门（`check()`）。

**铁律**：subagent 只写 `$REV/` 下自己的文件，不碰 `cache.json`、不跑 `ainiee_translate` 任何写命令。

## 先试点再铺全书

有人工校对过的章节就拿来当基准，用当时的备份重建旧译：

```bash
<PFX> -m ainiee_translate.batch split <PROJ>/work/cache.json.bak.<校对前> --stage review --range 128-437 --prefix b --out-dir $REV/groups
<PFX> -m ainiee_translate.review benchmark <PROJ>/work/cache.json --baseline <PROJ>/work/cache.json.bak.<校对前> --range 128-437
# … Reviewer/Challenger 跑 b 组（只打分，永不写回）…
<PFX> -m ainiee_translate.review score <PROJ>/work/cache.json b1 b2
```

判定门：**召回（剔除泄露段）≥ 60% 且 Challenger 精度 ≥ 80%** → 铺全书；否则先改清单/prompt。
`score` 里「报了但人工没改」的段要抽读——试点书里这一类多数是人工漏掉的真问题，人工基准本身有缺口。

- 备份轮转：`cache.json.bak.*` 默认只留 10 个，人工校对开始前**手动**复制一份 `cache.json.pre_review`（非 `.bak.` 后缀不会被清）。
- Claude Code 下整套流程用 `adversarial_workflow.js` 编排（主控只收一次结果）；各环节的子代理都用 `subagent_type: "ainiee-translate:worker"`，`model` 显式传。
- 组大小 200 段左右；同时 5 个 Opus 顺畅，**滚动派发**（完成一个补一个），别按波次等齐。Reviewer ~125k、Blind ~75k token 一组；Challenger 全审 ~100k，`--tier` 后约 1/3。
- 清单里的病例会泄露答案：项目病例放 `EXAMPLES.md`（config `leak_files`），基准打分看「剔除泄露段」那行。
- C/D 过目表按 severity 排序，severity 1 默认不改；用户否掉的自动应用项，用 `pick` 的反向（把 `offending`/`proposed` 对调写一条 finding）或直接手写 apply 文件回退，并 `review log --stage revert`。
