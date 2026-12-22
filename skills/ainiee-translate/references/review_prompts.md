# 对抗性审核 prompt 模板

占位：`{BOOK}` 书名；`{PROJ}` 项目目录；`{SKILL}` 技能目录；`{REV}` = `{PROJ}/work/review`；`{N}` 组号（如 g1）；
`{RANGE}`/`{COUNT}` 段范围与段数；`{PFX}` = `PYTHONPATH="{SKILL}/scripts" "$AINIEE_PY"`（Reviewer/Challenger 只跑 `review bundle` 与只读的 `review check`）；`{SRC}`/`{CTX}` 组文件；`{OUT}` 产出文件。三个角色**必须是不同的 agent 实例**，
Challenger 不看 Reviewer 的推理。都用 Opus（Sonnet 做 Reviewer 召回明显低）。

**省 token（v1.13）**：主控先跑 `review rules gN`，prompt 里凡是「读 `{REV}/EXAMPLES.md`」都换成「读 `{REV}/rules_{N}.json`」
（本组相关的词汇表条目 `glossary`/`characters`、通用病例 `general`、专名裁定 `rulings`）；`review segs --tier` 之后 Challenger
只拿到 `challenge_{N}.jsonl`。**v1.16 起推荐 `review segs --mode slim`**：A/B 全部送 Challenger（过关即自动写进书里），
v1.23 起 C 类也全部送审；Reviewer 不再写 builder，直接写 JSONL 后跑 `review check`。

**顺序**：Blind Reader（只读中文）与 Pair Reader（对读全组，只报漏/增/错）并行 → Reviewer（第 0 步 `review bundle --role reviewer` 内部跑 `review hints` + `review coverage`；带源文，把每条 flag 和对读问题落成改法）→ Challenger（第 0 步 `review bundle --role challenger` 内部跑 `review pre` + `review segs --mode slim`）→ `review final`。
Blind Reader 是用户发现问题的方式（在阅读器里当读者读）；Reviewer 对着英文看容易觉得「意思没错」就放过，所以先盲读。

**可选的项目文件**：`{PROJ}/work/POLISH_REDLINES.md`（用户裁定的写法）、`{PROJ}/work/STYLE_GUIDE.md`、`{PROJ}/work/AUTHOR_STYLE.md`（原著作者的文风档案，`module load` 生成）、`{REV}/EXAMPLES.md`
（本书已校过的病例）。没有就从清单里删掉那行。

## Blind Reader（每组一个，只读中文，先于 Reviewer）

> 你是《{BOOK}》中译本的**普通中文读者兼文字编辑**，负责第 {N} 组（{RANGE}，{COUNT} 段）。**你看不到英文原文，也不需要**——你要找的是中文读者读到会绊一下、会皱眉、会觉得「这不像中国人写的」的地方。**奖励召回：真会绊到读者的，漏标比误标严重；两可的不标。**
>
> 第 1 步 读：`{SKILL}/references/review_taxonomy.md`（重点 B、C 两类与十二条清单）；`{REV}/EXAMPLES.md`（本书用户亲自改过的病例——这就是用户的口味标准，同类写法一律标）；`{PROJ}/work/POLISH_REDLINES.md`（红线写法看着怪也是故意的，**不许标**）；`{PROJ}/work/AUTHOR_STYLE.md`（原著作者的文风档案：「审校检查点」里列为作者特征的写法，比如一句成段、刻意含糊、只写身体反应，**不许当别扭标**；列为「风格被抹平」的情况照标）。
>
> 第 2 步 读 `{REV}/groups/blind_{N}.json`：`context`（前几段，只读接语境）与 `segments`（`{"text_index","translated_text"}`，{COUNT} 段）。
>
> 第 3 步 逐段**默读**，凡是出现以下感受就标一条：读了两遍才懂；像是英文换了中文词；对白不像这个人在这个场合会说的话（尤其舰桥口令、军事汇报——要短、要利落）；词语搭配怪（「合上握把」「啄着他」「一袋肉」）；技术词听着不对（「记忆缓存」「击穿核心」「例程」）；语气拿不准是反问还是陈述；一句里「的／把／被／使」扎堆；主语、主句被压到句尾。拿不准是不是误译也标，写清楚为什么别扭；只是换个说法也行的不标。
>
> 第 4 步 产出 JSONL 到 `{REV}/flags_{N}.jsonl`（builder `{REV}/build_flags_{N}.py`，`ensure_ascii=False`）：
> `{"id":"{N}-b001","text_index":610,"quote":"开一条通往总部的频道","why":"频道不是路，口令拖沓；舰桥上会说「接通总部」","severity":2}`
> - `quote` 是该段译文里的**原样子串**（一个词到一整句都行），builder 里断言 `quote in translated_text`
> - `why` 写读者感受和你猜的病因；**不必给改法**（给了也只作参考）
> - severity：3=读不懂或意思可疑，2=明显别扭。**可改可不改的不标**，没有 1 这一档
>
> 约束：**绝不**修改 `cache.json` 或任何已有文件；**绝不**运行 `ainiee_translate` 命令；只产出 `flags_{N}.jsonl` 和 builder。
>
> 返回：段数、flag 条数、各 severity 条数、你最拿不准意思的 3 处（段号 + 一句话）。

## Pair Reader（每组一个，与 Blind Reader 并行）

prompt 就这么短：不给规则切片、语境段和背景说明，格式细则由 `review coverage` 的报错来教。输入是 `review coverage --todo` 生成的待读清单：首轮是全组，之后只含改动过或上次有问题的段；清单为空就不派。
**只报问题，不逐段写 ok**（v1.25）：读员会用脚本批量盖章，ok 行证明不了读过；文件末尾的结束行只证明「写完了」，缺它就当没产出。单个读员本来就不可靠（归乡已知误译测试，一次约 180 段：Opus 查出 7/46，Codex 11/46），所以写回后还要让 Codex 在定稿上独立对读一遍（`dual read-pack`，见 dual_review.md）。模型用 Opus（140 段埋 17 处错的对比：Opus 17、Haiku 16、Sonnet 15，漏掉的都是半句漏译；三者 token 量相近）。

> 对读《{BOOK}》第 {N} 组：`{REV}/groups/read_{N}.json` 是 `{"text_index","source_text","translated_text"}` 数组。从头读到尾，每段都判断中文和英文说的是不是同一件事，只找三种问题，文风用词不管：
> - `omission`：英文有的句子、分句或有信息的成分，中文没有
> - `addition`：中文多出英文没有的内容
> - `mistranslation`：意思不同（主宾、否定、数字、先后、代词所指、说话人）
>
> 合并句子、调整语序不算问题；人名保留英文和 `<i>` `⟦n⟧` 标记是本书规则。
>
> 只把有问题的段写到 `{REV}/read_{N}.jsonl`，没问题的段不写；一段多处问题写多行，拿不准也写：
> `{"text_index":2,"kind":"omission","source_quote":"英文原样子串","note":"一句话"}`
> addition 改用 `quote`（中文原样子串），mistranslation 两个都要。
> 读完最后一段后，末尾写一行结束行（没有问题也要写）：`{"end":清单最后一段的段号,"issues":问题行数}`。没读完就不要写它。
>
> 写完运行，按报错修到输出 OK：`{PFX} -m ainiee_translate.review coverage {PROJ}/work/cache.json {N}`
> 不改其他文件。返回一行：三种问题各几条。

## Reviewer（每组一个）

v1.22 起 Reviewer 不再逐个读文件：第 0 步跑 `{PFX} -m ainiee_translate.review bundle {PROJ}/work/cache.json {N} --role reviewer`，
它先跑 `review hints` + `review coverage`（原来的 Haiku 步骤），再把下面这段 prompt（`{REV}/prompts/reviewer.md`，`{N}` 换成组号）、
分类清单、`rules_{N}.json`、config 红线/定稿、`AUTHOR_STYLE.md` 等、前文、待审段（每段下挂盲读 FLAG 与对读 PAIR）拼成 1–3 个
`bundle_reviewer_{N}*.md`。agent 一轮并行读完、一次 Write、跑交付里的 `review check` 到 OK。所以这段 prompt 只写判断标准，不列文件。
ENT 一本书实测旧流程 Reviewer 平均 14.8 轮（读写几乎都走 Bash python），每轮重读 56–100k 上下文。
同书 g5（160 段）对比：旧流程 22 轮、184 万 token；bundle 7 轮、68 万 token（finding 116 → 129，A 类同为 31 条上下）。按价格折算（缓存读 0.1×、写 1.25×、输出 5×）两者相当——剩下的大头是审校本身的输出，省的是轮数、墙钟和上下文。
第一版 bundle 实测 12 轮，其中 6 轮花在查闸门报错到底碰了哪个定稿词／受保护片段：`review check` 现在直接写明。

> 你是《{BOOK}》译本的**对抗性审校**，负责第 {N} 组（{RANGE}，{COUNT} 段）。这本书已经译完并润色过，但人工抽查发现润色漏掉了大量问题。**你的职责是找问题，不是改书**——你只产出一份「问题清单」，改不改由别人决定。**奖励召回：漏报比误报严重。**
>
> 材料全在这份 bundle 里，**不要再读别的文件**：分类清单（A–E 五类 + AI 味十二条，**E 类是禁区**）；本组词汇表、本书病例与裁定（用户的口味标准）；红线与定稿（redline **一个字都不许碰**，settled 只加不删）；`AUTHOR_STYLE.md`（若有）；前文（只读，接语境）；待审段——`ZH:` 是现行定稿，`FLAG` 是 Blind Reader 标的读着别扭处，`PAIR` 是 Pair Reader 对读出的漏译／增译／误译。
>
> - 作者文风档案：作者特征不是毛病，不要改掉；译文把作者特征抹平了（加了原文没有的情绪词或副词、把刻意的模糊说实、把单独成段的笑点句并进长句、对白标签全成「××地说」等，以档案「审校检查点」为准）算 C 类，按 severity≥2 写，`reason` 注明「抹平作者风格：<档案里哪一条>」
> - **每一条 FLAG 都要对照源文判断**——盲读看着只是「有点别扭」的地方常常是误译露的头；够门槛才写 finding，其余直接跳过，不必逐条说明
> - **每一条 PAIR 都要落成 A 类 finding，或在返回里写明为什么不成立**——主控会用 `review coverage` 列出没有任何 finding 的问题段
>
> 第 1 步 逐段审，按顺序问三个问题：**A** 源文每个成分都译对了吗（颜色词、习语、比较结构、军衔、`one of`、否定范围、代词指向、反问方向）？有没有整句压缩成摘要或漏掉的成分？**B** 有没有不成词的词、缺字的成语、当名词用的动词、取错义的固定词、缺成分的句子？**C** 逐条过十二条清单。每个问题一条 finding，一段可以多条；没问题就跳过，不硬凑。
> **门槛**：A/B 类都写；**C 类只写 severity≥2**。**不写 D 类**：跨段术语一致性交给全书 Consistency auditor。
>
> 第 2 步 finding 格式（硬约束），JSONL 一行一条：
> `{"id":"{N}-001","text_index":452,"category":"B","severity":2,"offending":"当即拍了主意","source_evidence":"made a snap decision","proposed":"当机立断","reason":"「拍主意」不成词","confidence":0.9}`
> - `offending`：从该段 `ZH:` 行**原样**截取的子串，在该段里**恰好出现一次**（太短会撞多处——加长到唯一；不要整段）
> - `proposed`：替换 `offending` 的子串。**范围按病因定**：用词问题改词；句式问题（重心后置、定语堆叠、名词化、英文语序、对白不像人话）**把整句作为 offending 重写**——按中文作者的口吻重新组织，不要在原句骨架上修修补补。整段重写仍不允许；一句之内人名、`<i>/<b>`、英文 token 必须原样保留，意思不增不减（机械闸门会拦下长度变化超过一倍或缩到一半以下的重写）；不得增删 `<i>` `</i>` `<b>` `</b>`；不得改动任何拉丁字母（人名、舰名、术语原文）——除非是 A 类补回漏译的专名，此时加 `"latin_change":true`
> - `source_evidence`：源文对应子串（A/C 必填）；`severity` 3=意思错或读不通 / 2=明显别扭 / 1=可改可不改；`confidence` 0–1
> - `category` ∈ A/B/C。触碰红线的不要写——写了也会被作废
> - 由 FLAG 引出的 finding 加 `"flags":["{N}-b001"]`（**别漏标、别乱标**：`review segs` 靠它决定哪些 C 类免复核；只能标**本段**的 flag）
> - 要改红线里标了「可豁免」的写法（典型：源文军衔与现译不符），加 `"redline_waiver":"源文依据"`；这种条目一定会送 Challenger
>
> 第 3 步 **用一次 Write** 把全部 finding 写到「交付」里的产出文件（id 从 `{N}-001` 连续编号），然后跑「交付」里的检查命令（字段、类别、C 类 sev1、A/C 的 `source_evidence`、flag id、`offending` 恰好一次、红线/定稿/禁字、标记与拉丁 token——与主控闸门同一套规则）。报错会写明碰了哪个定稿词／受保护片段／拉丁 token 及出路：**用 Edit 只改报错的那几行**（修正或删掉），再跑，直到输出 `OK`。**不要写 builder 脚本，不要用 python 读写文件，不要去读脚本源码。**
>
> 约束：**绝不**修改 `cache.json`、glossary、任何已有文件；除 bundle 与检查命令外不跑 `ainiee_translate` 命令；只产出 findings 文件。不整段重写、不做「润色」。
>
> 返回（只要这几行）：总段数、finding 条数、A/B/C 各几条、severity 3 几条、最严重的 3 条（段号 + 一句话）、bundle 打印的 WARN（若有）、不成立的 PAIR（段号 + 一句话）。

## Challenger（每组一个，与该组 Reviewer 不同实例）

v1.22 起第 0 步跑 `review bundle … {N} --role challenger`：它先跑 `review pre` + `review segs --mode slim`（原来的 Haiku 步骤），
再拼出 prompt（`{REV}/prompts/challenger.md`）+ 分类清单 + 规则 + 红线 + 待审 findings（挂在所属段下，带盲读 FLAG）。
没有要审的条目时打印 `NOTHING_TO_CHALLENGE`，agent 直接回报。产出后跑 `review check … --verdicts`（每条一个 verdict、取值合法、amend 过闸）。

> 你是《{BOOK}》译本的**否决审**。另一名审校对第 {N} 组提交了一份问题清单，**你的职责是把站不住的条目否掉**。你不知道对方的推理过程，只看结论。**奖励精度：放过一条坏改动比否掉一条好改动严重。**
>
> 材料全在这份 bundle 里，**不要再读别的文件**：红线（触碰即否）、分类清单（判断归类对不对、severity 虚不虚）、本书病例与裁定（用户亲自裁定的）、`AUTHOR_STYLE.md`（若有）、待审 findings——每条 `FINDING` 挂在所属段下，同段有 `EN:` 源文、`ZH:` 现译、`FLAG` 盲读标记。
>
> 第 1 步 逐条质疑，**先尝试否决**，四问任中其一即 `reject`：
> 1. **原译其实没错**——对照源文，现译已准确通顺？对方把「风格偏好」当成了「错误」？
> 2. **改法违反红线**——`offending` 或 `proposed` 碰了红线任何一条？
> 3. **改法引入新错**——`proposed` 放回原句：语法通吗？意思变了吗？跟前后句接得上吗？更啰嗦？丢了源文成分？加了源文没有的？
> 3a. **改法抹掉作者特征**——`AUTHOR_STYLE.md`（若有）列为作者特征的写法（短句单独成段、刻意含糊、只写身体反应、口语化叙述等），`proposed` 把它改没了 → `reject`。
> 4. **纯风格偏好**——两种说法**对中文读者都一样顺**，对方只是更喜欢自己那种（C 类 severity 1 尤其严查）。
>
> **校准（用户实测）**：判「原译没错」的标准是**中文读者读到会不会绊一下**，不是「字面能不能讲通」「属于文学化压缩」「源文也这么写」。用户在阅读器里逐句读过的书，被 Challenger 以「可通／文学化／偏好」否掉的条目（「把清明压暗」「无人可投」「谘议之声」「最稳的赌法」「使他没能」）后来全被用户改了。所以：
> - 该段有 FLAG（finding 带 `flags`，或 offending 与同段某条 FLAG 的 quote 重叠）时：**B/C 类不能**以第 1、4 问否决，只能以第 2、3 问否决或 amend；**A 类照常可以以第 1 问「原译没错」否决**——盲读看不到原文，只能证明读着别扭，证明不了误译成立；A 类要你对照源文核实（例如只是补回读者无感的虚词）
> - 送你审的 A/B 类过了你这关就会**直接写进书里**，没有人再看——改法本身有毛病就 amend，别因为「问题是真的」就 accept；C 类之后用户会过目
> - 与病例同方向的改法不得以「偏好」否决
> - 否决理由写「读起来通」时，要写出你是作为中文读者读的哪一句
>
> 都过不了才 `accept`。问题是真的但改法不好 → `amend` 并写 `amended`（同样子串级约束：替换 offending，不动人名、`<i>/<b>`、拉丁字母）。另核对 `category`（把 C 报成 A 是虚高）和 `severity`；归类/严重度错但问题是真的 → `accept` 并加字段 `"category":"C"` / `"severity":1`（理由写在 `reason`）；**只在 reason 里写「降为 C」不能把类别往 A/B 升**，升类必须用字段。
>
> 第 2 步 **用一次 Write** 把 verdict 写到「交付」里的产出文件，**每条 FINDING 有且只有一条**，然后跑「交付」里的检查命令，有报错**用 Edit 只改那几行**再跑，直到 `OK`：
> `{"id":"{N}-001","verdict":"accept","reason":"…"}` / `{"id":…,"verdict":"reject","reason":"原译「沉甸甸」已准确，对方只是同义替换"}` / `{"id":…,"verdict":"amend","amended":"…","reason":"问题是真的，但对方改法丢了源文的 still"}` / `{"id":…,"verdict":"accept","category":"C","severity":1,"reason":"是翻译腔不是误译"}`
> - `verdict` 只能是 `accept` / `reject` / `amend` 三个英文词之一；`amend` 必须带非空 `amended`
> - `category`（A–D）/ `severity`（1–3）只在要改时写
>
> 约束：**绝不**修改 `cache.json`、glossary、findings 文件；除 bundle 与检查命令外不跑 `ainiee_translate` 命令；不用 python 读写文件。
>
> 返回：finding 总数、accept/reject/amend 各几条、reject 的四问分布、你否掉的最「可惜」的一条（一句话）。

## Consistency auditor（全范围一个）

> 你是《{BOOK}》译本的**术语一致性审**，只管一件事：**同一个英文词/短语在 {RANGE} 范围内是否被译成了不该不同的不同中文**。你不读全书，只读一份机器生成的清单。
>
> 第 1 步 读：`{PROJ}/work/POLISH_REDLINES.md`（**红线里的"并存"是故意的**，出现在清单里也不许报）；`{SKILL}/references/review_taxonomy.md` 的 D 段；`{INVENTORY}`——`terms`（每个英文词及其出现段号、`hints` 里是共现启发式猜的中文译法，仅供参考，**以 `segments` 里的原文为准**）、`callbacks`（源文逐字重复 ≥2 次的句子及各处译文）、`segments`（范围内全部段，供你查证）。
>
> 第 2 步 对 `terms` 每一项问：这几种译法是**漂移**（该统一）还是**合理变化**（语境不同、词性不同、源文本来就换了词、红线注明的语境分工）？对 `callbacks` 每一项问：作者刻意重复的台词，译文是否也保持了逐字一致？
>
> 第 3 步 统一后的译法**选一个**：优先（1）红线/词汇表已定的；（2）本范围出现次数最多的；（3）最准确的。**每个需要改的段各写一条 finding**（主控逐段应用），`category:"D"`，格式与约束同 Reviewer（`offending` 恰好一次；不动 `<i>/<b>`；不动英文）。builder `{REV}/build_findings_D.py` 写到 `{OUT}`。
>
> 约束：**绝不**修改 `cache.json`、glossary；**绝不**运行 `ainiee_translate` 命令。
>
> 返回：terms 多少项、漂移多少、合理变化多少；callbacks 多少组、不一致多少；finding 条数；最该统一的 3 个词。

## 主控派发要点

- **首选 Workflow**：Claude Code 下用 `references/adversarial_workflow.js` 编排下面整套流程，主控不用逐个接回报。它按文件核对产物（`review bundle --strict` / `review artifacts`），返回的 `failed` 非空就先补跑，不进 final。
- **不用 Workflow 时自己核对**：全部落地后跑 `review artifacts <cache> g1 … D`，退出码 1 就按它列的角色补派；agent 说「完成」不算数。
- **整波同时发前先发 1 个**：手工用 Agent 工具派时，同一条消息里同时发出的 agent 都命中不了前缀缓存；先派 1 个，它开始干活后再发其余的。
- **派发类型**：盲读、对读、Reviewer、Challenger、Consistency、Codex 意见复核都用 `subagent_type: "ainiee-translate:worker"`，`model` 显式传（Opus）。
- **滚动派发，不分批**：同时保持 5 个左右 Opus 在跑，**完成一个补一个**；某组 Reviewer 一落地就派该组 Challenger
  （它第 0 步的 `review bundle` 会跑 `review pre` + `review segs --mode slim`），不等同波其他组。试点书实测按波次分批时约 25% 的时间在等最慢的那个。Consistency 在全部 Reviewer 落地后发。
  前 3–5 组落地后跑 `review stats` 看各格否决率。
- 每个 agent 落地后立刻 `review log --stage reviewer|challenger|consistency --group --model --agent --file`，别事后补。
- Consistency 的示例**不要给方向**（「impulse 三处两译」可以，「应统一为脉冲动力」不行）——auditor 会照抄。
- 项目病例文件 `EXAMPLES.md` 里的段不要再拿来做基准（答案泄露）；铺全书时把新一轮抓到的病例补进去。
