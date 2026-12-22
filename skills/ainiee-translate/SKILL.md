---
name: ainiee-translate
description: Use when the user wants to translate a novel/epub end-to-end on the coding agent itself (Claude Code or Codex; no AiNiee app), AiNiee-style — parse, build a locked glossary, translate chapter by chapter following rules (names preserved, title 3-way, term consistency), write back and export. Triggers on "用 agent 翻译这本书", "agent 版 aniee 翻译", "把这本 epub 翻译了" and similar.
---

# ainiee-translate 技能指南

## 总览

本技能让 **编码 agent 本身（Claude Code / Codex 等）** 充当翻译引擎，配合一组确定性 Python 管道脚本，把一本 epub/txt 小说**端到端翻译**：

```
parse → 构建锁定词汇表 → 逐章翻译（agent 按规则） → 写回缓存 → 导出成品
```

- Agent IS 翻译引擎：无需调用任何外部 API；翻译质量由 agent 按规则实时应用保证。
- **不限于中译**：支持任意源语言 → 目标语言（`{source_language}` 解析时自动检测、`{target_language}` 由用户指定）；本指南以中文为例，其他目标语言同理。
- 进度状态驱动（`translation_status`）：中断后重跑自动从首个未译段继续，天然可恢复。
- 每批写回（有实际改动时）自动备份（时间戳）：`cache.json.bak.YYYYMMDD_HHMMSS`。

本技能自带管道脚本（`scripts/ainiee_translate/`），无需单独 `pip install` 本包；只需一个装了几个轻量库的 Python venv（见下）。

### 推荐流程与模型（出版级，两本书实测）

| 阶段 | 做法 | 依据 |
|---|---|---|
| 翻译 | Opus 或 Fable 按章并行（`batch bundle` 一次读、一次写）；**正文不用 Haiku** | Haiku 问题量是 Opus 13 倍、严重问题 31 倍，并行墙钟不省、token 反多 20% |
| 意义审 | 换一个模型族再审一遍（如 Opus 译 → Fable/GPT 审，或两者都审后 `review dual-merge`） | 单一审校必漏：两轮同族审校之后，第三方模型仍查出 3 条剧情级误译 |
| 风格审 | 对抗性审核（步骤 7.5），C/D 类用 `review pick --min-sev 2` | 意义审之后，对抗审仍改了 230 段翻译腔 |
| 复审 | 只审改过的段：`batch split --changed-since <审前快照>` / `cache dump --changed-since` | 全书重读的大头是没改过的段 |

预算紧时顺序砍：先砍「同族第二审」，再把对抗审的盲读换成便宜模型试跑（`review stats` 看否决率）；意义审不砍。
每个 agent 收工就 `review log --stage <阶段> --model <模型> --tokens <总 token> --segments <段数>`，`review ledger` 出每阶段 token/段，下一本书按数据删层。

### 项目状态文件（`work/` 下，所有阶段共读）

- **`decisions.json`**（`state` 命令维护）：`settled` 已定口径（审校闸门视为定稿、不许删；同一 `--dst` 配不同 `--src` 各存一条）、`errata` 原文笔误、`tag_exceptions` 段级标记数例外（写回/验收/audit 都认）、`lint` 本书规则（正则命中即警告，如「巨龙…他们」）。`state card --range A-B` 出一张紧凑规则卡，`batch bundle` 和 `review rules` 自动带上。
- **`provenance.jsonl`**：`batch apply --source codex|dual|editor|user|adversarial` 记录每段改了什么、为什么；意义修正删掉的说法，之后的审核提议若要改回去，闸门以 `E_reverts_fix` 拒收。
- **`export.json`**：成品书名、语言、**固定的 `dc:identifier`**（首次导出生成，之后不变，阅读器里覆盖原条目而不是新增一本）、交付路径。

---

## 前置依赖与安装（重要）

`parse`/`export` 现在**自包含**：解析/导出模块随技能打包在 `scripts/ainiee_translate/_vendor/` 下（改写自 AiNiee、剥离了其 App 框架），**无需克隆 AiNiee 仓库**，只需一个装了几个轻量库的 Python。自带格式：epub/txt/md/docx/xlsx/pptx/csv/srt/vtt/ass/lrc/po/json 系列等，以及 **PDF**（PyMuPDF 读文字层；扫描件/公式书导入 MinerU 结果，见 [PDF 翻译](references/pdf_workflow.md)）。仅 Windows Office 转换未自包含——要用时设 `AINIEE_REPO` 回退到 AiNiee。

**一次性准备：**

1. **确认本技能的安装位置**。把本 `ainiee-translate/` 文件夹放进 agent 的 skills 目录：
   ```bash
   ~/.claude/skills/ainiee-translate/     # Claude Code
   ~/.codex/skills/ainiee-translate/      # Codex（OpenAI Codex CLI）
   ```
   下文用 `$SKILL_DIR` 指代它。**在 Codex 等非 Claude Code 平台使用、以及工具名（Bash/Task/TodoWrite…）对照见 [`references/codex-tools.md`](references/codex-tools.md)。**

2. **建一个 venv 并装依赖**（任意 Python ≥ 3.12）：
   ```bash
   python3 -m venv ~/.venvs/ainiee-translate
   ~/.venvs/ainiee-translate/bin/pip install \
     msgspec beautifulsoup4 lxml rich openpyxl polib python-pptx chardet pymupdf
   ```

3. **设置两个路径变量**（每个新终端；或写入 shell profile）：
   ```bash
   export SKILL_DIR=~/.claude/skills/ainiee-translate            # 本技能安装目录
   export AINIEE_PY=~/.venvs/ainiee-translate/bin/python         # 上面 venv 的 python
   # 可选：仅 Office(Windows) 转换这类未自包含格式时，回退到 AiNiee：
   # export AINIEE_REPO=/path/to/AiNiee
   ```

**命令前缀（后文用 `<PFX>` 代替）：**

```bash
PYTHONPATH="$SKILL_DIR/scripts" "$AINIEE_PY"
```

> 管道脚本以 `ainiee_translate` 包形式打包在 `$SKILL_DIR/scripts/` 下，`PYTHONPATH` 指向该 `scripts` 目录即可 `-m ainiee_translate.<module>` 调用。`AINIEE_REPO` 只有 Office 回退才需要；不设也能跑自带格式（含 PDF）。

**自检命令（确认环境就绪）：**

```bash
PYTHONPATH="$SKILL_DIR/scripts" "$AINIEE_PY" \
  -c "from ainiee_translate import io_dispatch; print('formats OK:', io_dispatch.supported_extensions())"
```

---

## 步骤 1：准备工作目录

每个翻译项目独立一个工作目录（下文用 `$WORK` 指代）：

```bash
export WORK=~/my-book          # 自取
mkdir -p "$WORK/work" "$WORK/out"
```

---

## 步骤 2：解析输入书籍

将 epub/txt 解析成 `cache.json`（AiNiee `CacheProject` 格式）：

```bash
<PFX> -m ainiee_translate.parse \
  --input /path/to/book.epub \
  --type AutoType \
  --out "$WORK/work/cache.json"
```

- `--type`：`AutoType`（自动检测）、`Epub`、`Txt` 等，默认 `AutoType`。
- **PDF**：默认 `--pdf-backend pymupdf`（文字层，重排段落、去页眉页码、保留斜体、按书签分节）；扫描件/公式书用 `--pdf-backend mineru [--mineru-dir <MinerU 输出>]`。先读 [PDF 翻译](references/pdf_workflow.md)，并看 stderr 里删掉的页面杂项对不对。之后的步骤与 epub 相同。
- 成功后打印：`parsed N items -> work/cache.json`。一段都没解析出来（格式不支持等）则报错退出、不写文件。
- `--out` 已有译文时拒绝覆盖（重新解析会清空译文）；确要重来加 `--force`，旧 cache 先备份。
- **默认只译正文**：解析后立刻跑 `scope` 划定范围（见下「步骤 2.5」）。
- **epub 的行内排版会被保留**：源书的斜体/粗体（`<i>`、`<em>`、`<span class="italic">` 等各种写法）在 `source_text` 里统一成 `<i>…</i>` / `<b>…</b>` 标记，导出时按该段原文的实际写法还原。翻译时**原样保留标记**（见 `references/translation_rules.md`），不要再用『』手动标斜体。
- **epub 的段内链接也会被保留**：脚注引用、超链接、锚点（`id`）、行内图片、换行（`<br/>`，诗行）在 `source_text` 里写成 `⟦n⟧`（整个元素，照抄不译）或 `⟦n⟧…⟦/n⟧`（包住的链接文字照译），原 HTML 存在该段 `extra.epub_tokens`，导出时只还原这些存档片段。译文里每个占位符恰好一次；缺、多、改号由写回闸门以 `token_mismatch` 拒收（不受 `--allow-tag-mismatch` 豁免）。只对新解析的项目生效；存量项目 `repair` 不会补占位符。
---

## 步骤 2.5：划定翻译范围（只译正文 + Historian's Note）

书评、版权页、献词、题记、致谢、作者简介、出版社注册/广告页、他书试读都不译：标成排除（状态 7），agent 不会读到，导出保留原文。封面后从正文摘一段做钩子的**本书节选**要译：段落大半在正文里重现的文件，scope 自动判为 `own excerpt` 保留（理由列可见），译时相同段沿用正文译文。

```bash
<PFX> -m ainiee_translate.scope "$WORK/work/cache.json"            # 预览：每个书内文件一行 keep/DROP + 理由 + 字数
<PFX> -m ainiee_translate.scope "$WORK/work/cache.json" --apply    # 写入（先备份）
```

按每个文件的第一段判断：章号（数字 / 罗马数字 / One / Chapter…）、Part/Book/Act、Prologue/Epilogue/Interlude、Historian's Note → 保留；
≤6 词的全大写或「月份 年份」分部/日期标题 → 保留（它们是正文结构）；**两份目录（ncx 与书内 Contents 页）都保留**（译完用 `cache fill-dupes --apply` 把章节标题抄过去，不必再译一遍；匹配时忽略 ⟦n⟧ 链接/锚点占位符，抄过去时按目标段首尾的占位符重新包好；占位符在文字中间的段跳过并列出，要手工译；它走写回闸门，标记对不上的段会列出来拒收，那几段也手工处理）；
最近一个保留的正文文件之后、≥200 词的散文文件按「正文续篇」保留（防止以「NORTH WATCH CAMP, DAY 47」这类电头开头的间章正文被误排除）；以「For …」开头的文件不足 200 词才当献词；紧跟「Part One」的短文件是分部副标题：标题保留，其后整段斜体的题记排除；其余排除。
要把某段范围拉回翻译（本书例外要译题记等）：`cache set-status work/cache.json --range 38-50 --from 7 --to 0 --apply`（`--from/--to` 只接受 0/1/2/7）。
预览里判错的用 `--keep <id>` / `--drop <id>` 纠正；已 `--apply` 过的书再 `--apply --keep <id>`，该文件已排除、无译文的段恢复成未译。
单个 txt（没有文件结构）和以非拉丁文字为主的源文，`scope` 只打印一句说明、不做任何标记——目前只适用英文源文。三本实测书的非正文只占 1–1.7% 字数——省的主要是 agent 的注意力和一批无谓的审核，不是大钱。

## 步骤 2 附：修复存量项目的行内标记与空格（`repair`）

v1.4.1 及更早版本的 epub 解析用 `soup.get_text(strip=True)` 抽文本，有两个后果：
①**丢掉行内斜体/粗体**；②对每个文本片段单独 strip 再无缝拼接，把片段间的空格挤掉，
产生系统性粘连词（`her <i>blade</i> fell` → `herbladefell`）。解析层已修复；
**存量项目**不必重新解析（那会丢掉已有译文），用本命令从每段的 `extra.original_html`
就地重建 `source_text`：

```bash
# 预览（默认不写）
<PFX> -m ainiee_translate.repair ~/my-project/work/cache.json
# 写入（自动时间戳备份）
<PFX> -m ainiee_translate.repair ~/my-project/work/cache.json --apply
# 列出「补回了标记、但已有旧译文」的段——这些段的译文缺斜体，需重做
<PFX> -m ainiee_translate.repair ~/my-project/work/cache.json --list-marked
```

只改 `source_text`，不动译文与状态；已带 `⟦n⟧` 占位符的段（新版解析）跳过，预览里单列跳过数。补回的标记不会自动进旧译文，所以：
`--apply` 之后跑 `--list-marked`，把列出的段重做后用 `batch apply`（按段保住原状态）写回即可。

---

## 步骤 3 替代：导入用户自译稿（整本 txt/md）

用户已经自己译完、只要 agent 审校和出书时，不翻译，搬运（`/ainiee-translate:import-translation`）：parse 英文底本后

```bash
<PFX> -m ainiee_translate.user_import align "$WORK/work/cache.json" <译稿.txt> --out-dir "$WORK/work/import"
# Workflow 跑 references/import_workflow.js（args.groups = work/import/groups.json）：每组一个 Sonnet worker 原样搬运 + 补 <i>/<b>，自己 check 到 OK
<PFX> -m ainiee_translate.user_import merge "$WORK/work/import"          # 重跑 check → final.jsonl + missing.json
<PFX> -m ainiee_translate.batch write "$WORK/work/cache.json" "$WORK/work/import/final.jsonl"
```

按章匹配（目录页重复章名取正文那份），章内行级 DP 只给参考位置；`check` 强制「译文是用户原文的原样片段、用户每行都用上、标记个数与英文一致」。纯句级机械对齐会错位串段，不用。`missing.json` 是用户稿里没有的段，主控补译。

---

## 步骤 2 替代：导入已有项目（含 AiNiee 缓存）

不必每次从头解析。若已有一个翻译缓存——AiNiee 的工程缓存（`AinieeCacheData.json`）或另一个 ainiee-translate 项目的 `cache.json`（同为 `CacheProject` 格式）——可直接导入，再续翻/润色/校验/导出。

- 列出可导入的 AiNiee 工程（扫描 `~/Library/Application Support/AiNiee/ProjectCache`，可用 `AINIEE_CACHE_DIR` 覆盖）：

  ```bash
  <PFX> -m ainiee_translate.project list
  ```

  每项给出 `project_id`、`project_name`、`input_path`（原书）及状态计数（未译/已译/已润色/已排除）。

- 导入到项目（项目 ID 用 `--ainiee`，缓存文件路径用 `--cache`）：

  ```bash
  <PFX> -m ainiee_translate.project import --ainiee <项目ID> --work "$WORK"
  # 或：--cache /path/to/AinieeCacheData.json --work "$WORK"
  ```

  把缓存规范化进 `$WORK/work/cache.json`（已存在则先时间戳备份），并打印 `input_path` 与状态计数。

导入后按状态接续：还有未译段→步骤 5 续翻；已译待润色→步骤 6.5 润色；直接出成品→步骤 6 导出（原书路径见 `input_path`）；查残留→步骤 7。

---

## 步骤 3：构建并锁定词汇表

从 AiNiee 公共术语表（`prompt_dictionary_data`）和可选的项目分析缓存（`analysis_v1`）生成锁定表：

```bash
<PFX> -m ainiee_translate.glossary \
  --config "<AiNiee config.json 路径>" \
  --analysis "<项目分析缓存路径（可选）>" \
  --out "$WORK/work/glossary.locked.json"
```

- `--config`：AiNiee 的 `config.json`，路径随平台而异：
  - macOS：`~/Library/Application Support/AiNiee/config.json`
  - Windows：`%APPDATA%\AiNiee\config.json`
  - Linux：`~/.config/AiNiee/config.json`
  - 找不到时，在 AiNiee 应用的设置/数据目录里定位 `config.json`。
- `--analysis` 可省略（无项目分析时跳过），形如 `.../ProjectCache/<project_id>/AinieeCacheData.json`。
- 生成后，**必须人工 review 并锁定**：检查人名分类（是否保留原文）、地名/种族译法、音译唯一性。复核时特别注意：自动清洗按姓氏末词归并同一角色，可能把**同姓的不同角色**误并为一条——检查每条的 aliases 里没有混入另一个人。
- 锁定表格式：

```json
{
  "characters": [
    {"id": "c.james-marlow", "canonical": "James Marlow", "render": "James Marlow",
     "aliases": ["Marlow", "Jim"], "recognition_only": ["Jimmy"], "gender": "M", "note": "船长"}
  ],
  "terms": [
    {"id": "t.the-ravensguard", "src": "the Ravensguard", "aliases": ["the Raven Guard"], "dst": "鸦卫军", "category": "faction"},
    {"id": "t.spire", "src": "Spire", "dst": "尖塔", "note": "城中的塔"},
    {"id": "t.spire-2", "src": "Spire", "dst": "斯拜尔号", "note": "飞艇名"},
    {"src": "Highmark", "dst": "Highmark", "keep_source": true}
  ],
  "non_translate": [{"marker": "<i>", "category": "tag"}]
}
```

- `id`（可选，稳定）：`build` 与 `merge-newterms` 自动给；老表用 `glossary ids --locked <表> --apply` 补。改 `src`/`dst` 时 id 不变，审核记录按 id 指认条目。
- 人物 `aliases` 是**可以照写**的别名（verify 要求原样保留）；`recognition_only` 只用来**认出**这个人——原文出现时译文要写 `render`，译文里出现它本身报 `discouraged_name`（昵称、误拼、旧译名放这里）。
- 术语 `aliases`：同一术语的其他原文写法，要求同一个 `dst`。
- **同形多义**：同一原文的不同含义各建一条，**每条都写 `note` 说明是哪个意思**；lint 认可后，verify 对该原文接受任一条的译名。两个不同的人共用同一别名（同姓）也一样：两条都写 `note` 区分，`alias_collides` 不再报。没写 `note` 的重复照旧报 `duplicate_term` / `alias_collides`。

---

## 模块（可选）：一套设置应对不同书

「模块」= 一个可复用的任务设置包，存于 `~/.ainiee-translate/modules/<名字>/`，含：翻译提示词、润色提示词、词汇表、禁翻表、风格/世界观/角色、源/目标语言。同一个技能/插件靠切换模块应对不同小说/文档。

- 导入 AiNiee profile 为模块：`<PFX> -m ainiee_translate.profile import --profile <profile.json> --name <名字>`
- 新建空模块：`<PFX> -m ainiee_translate.module create <名字> [--source-language X --target-language Y]`
- 列出/查看：`<PFX> -m ainiee_translate.module list` / `show <名字>`
- 加载进项目：`<PFX> -m ainiee_translate.module load <名字> --work ~/my-project [--author <slug>]`

加载只是把模块的 `translate_prompt.md`→`work/user_prompt.md`、`polish_prompt.md`、`glossary.locked.json` 拷进项目 `work/`——即后续步骤本就在读的文件（模块里空白的提示词、没有条目的词汇表不覆盖项目里已有的非空文件；模块词汇表比项目表少条目时照常覆盖并备份，打印少了几条）。**不用模块的项目，流程与下文完全一致。**

**作者档案**：模块若带 `authors/`（`index.json` 登记作者名，`<slug>.md` 是档案），加载时按原书 epub 的作者名（`cache.json` 的 `input_path` → dc:creator）匹配档案，拷成 `work/AUTHOR_STYLE.md`，打印 `author: <slug>`；所以**先 parse 再 load**。匹配不到会打印警告：已有档案的用 `--author <slug>` 指定，新作者按模块 `authors/README.md` 建档后再 load。档案管文风（句长、对白标签、描写手法、该保留什么），不管口径；与 `user_prompt.md`、锁定表冲突时以后者为准。并行 bundle 自动带上它；串行翻译、润色、对抗性审核的各角色都读它。 此外 `prompt.py` 还能从 AiNiee 配置/profile 提取所选系统提示词（`--translate-system`）与润色提示词（`--polish`）。命令行入口见附录 C。

---

## 步骤 3+：用户自定义提示词（可选，像 AiNiee 一样自己写规则）

翻译规则分两层，**领域/风格规则不写死在技能里**——和 AiNiee 一样由用户自己写：
- **通用层（技能自带）**：`references/translation_rules.md`，即 AiNiee 原生标准提示词（逐行、保留标记、忠实准确）。
- **项目层（用户自己写）**：人名怎么处理、头衔怎么摆、对话风格、世界观、示例等，全由用户提供。

两种来源：
1. **复用 AiNiee app 的提示词设置**（推荐）：你在 AiNiee 里配的「自定义系统提示词 / 角色介绍 / 写作风格 / 世界观 / 翻译示例」都存在 `config.json`，按各自开关汇总成一份：
   ```bash
   <PFX> -m ainiee_translate.prompt --config "<AiNiee config.json>" --out ~/my-project/work/user_prompt.md
   ```
   （读取 `translation_user_prompt_data` / `characterization_data` / `writing_style_content` / `world_building_content` / `translation_example_data`，仅纳入开关打开的部分。）
2. **手写项目提示词**：直接在 `~/my-project/work/user_prompt.md` 写你的规则（如「人名保留原文」「军衔后置」等）。

翻译时 agent 遵循：**AiNiee 原生原则（translation_rules.md）＋ 用户自定义提示词（user_prompt.md，若有）＋ 锁定表（术语表/角色表）**。技能本身不预设任何特定题材的规则。

---

## 步骤 4：选择介入模式

开始翻译前，与用户确认介入模式：

| 模式 | 行为 | 适用场景 |
|------|------|---------|
| **A 抽样自动（默认）** | 先译约 1 章展示给用户确认风格和规则对齐；之后自动逐章。遇到锁定表外的歧义新实体时停下询问。 | 第一次翻译新书 |
| **B 每章过目** | 每章译完后展示给用户，点头确认后写回，再译下一章。歧义实体停下询问。 | 用户想细粒度监控 |
| **C 全自动** | 整本一次性译完写回，歧义实体不停止，记入 `needs_review` 列表，最后统一报告。| 已熟悉风格、快速跑完 |

---

## 步骤 5：翻译循环

### 5a. 读取未译批次

```bash
<PFX> -m ainiee_translate.batch read \
  "$WORK/work/cache.json" \
  --size 100
```

输出：JSON 数组，每项包含 `text_index`（段落编号）和 `source_text`（源文）：

```json
[
  {"text_index": 1, "source_text": "The room fell silent."},
  {"text_index": 2, "source_text": "Marlow studied the letter."}
]
```

**恢复机制**：`read` 只返回 `translation_status = UNTRANSLATED` 的段落。重跑时自动跳过已译段，从断点继续。

### 5b. Agent 翻译

**Agent 本身就是翻译引擎。** 读取上一步的 JSON，逐段按以下规则翻译：

1. **通用规则**见 `references/translation_rules.md`（AiNiee 原生：逐行对应、保留标记、忠实准确）。
2. **项目规则**（人名保留、头衔摆放、风格等）见用户自定义提示词（步骤 3+，由用户自己写，不写死在技能里）。
   `work/AUTHOR_STYLE.md`（若有，模块加载时按原书作者生成）：动笔前读一遍，译文要保住原著作者的文风。
3. **人名/术语** 以锁定表（术语表/角色表）为唯一真相源；`render` 为英文则保留原文。
4. 遇到锁定表外的新实体：模式 A/B 停下询问用户；模式 C 用锁定表最近匹配或保留原文，并记入待审列表。

将翻译结果写成 JSON 文件：

```json
[
  {"text_index": 1, "translated_text": "房间里一片寂静。"},
  {"text_index": 2, "translated_text": "Marlow 端详着那封信。"}
]
```

保存为 `$WORK/work/translations_batch_001.json`（命名自取）。

### 5c. 写回缓存

```bash
<PFX> -m ainiee_translate.batch write \
  "$WORK/work/cache.json" \
  "$WORK/work/translations_batch_001.json"
```

- 有实际改动的写回先创建带时间戳的备份 `cache.json.bak.YYYYMMDD_HHMMSS`（全部被闸门拒收、或内容与状态都没变的写入不备份，所以反复重试一个坏文件不会把有效还原点轮转掉；默认只保留最近 10 个，`AINIEE_BACKUP_KEEP` 可调，0 = 不清理；手工备份如 `cache.json.pre_xxx` 不受影响）；写入是原子的（临时文件 + rename），并持有 `cache.json.lock` 文件锁。
- **写回闸门**：空译文、`⟦n⟧` 链接占位符没有各留一次、`<i>`/`<b>` 数量与源文不符、标记反序或交叉嵌套（`</i>…<i>`、`<i>…<b>…</i>…</b>`、与 `⟦n⟧…⟦/n⟧` 交叉——都报 `tag_mismatch`）、未知 `text_index` 一律拒收并逐条列出，其余照写；退出码 1 表示有拒收。项目规则允许标记数变化（如中译书名从 `<i>` 改《》）时加 `--allow-tag-mismatch`（只放行数量，嵌套错乱照拒）；`--force` 只放行这类 lint 拒收。同时统计风格警告（半角标点、「」、长度比异常等，见 `audit`）。
- **只写未译段**：段已是已译 / 已润色 / 已排除时拒收（`already_translated` / `already_polished` / `excluded`），防止旧的 `trans_N.jsonl` 把润色、修正过的译文盖回初译。改已有译文用 `batch apply`；确要整段重译加 `--overwrite`。`--force` 不放行这一条。
- **不改回受保护修正**：新文本带回 `dual`/`codex`/`user`/`editor` 修正删掉的说法时拒收 `reverts_fix`（`polish write`、不带受保护来源的 `batch apply` 同样），`--force` 不放行；确要改回用 `batch apply --source user`。
- 可以一次给多个文件，也接受 **JSONL**（每行一个 `{"text_index","translated_text"}`）：`batch write cache.json t1.json t2.jsonl …`——一次备份、一次加载、一次保存。
- 成功后打印：`applied N of M`。重复执行步骤 5a → 5c 直到 `batch read` 返回空数组（`[]`）为止。

---

## 步骤 5+：多 agent 并行翻译（可选，大书加速）

书很大、章节相互独立、且**风格已用模式 A 锁定**后，可派多个 subagent 并发翻译不同章节范围，
墙钟时间≈最慢的 agent（实测 11 章 1704 段用 7 个 agent 约 9 分钟译完）。编排的每一步都是一条命令：

```bash
<PFX> -m ainiee_translate.scan "$WORK/work/cache.json" --locked "$WORK/work/glossary.locked.json" --mode pending   # 开译前：未译部分里反复出现、已译部分没有、表里也没有的新词→ 先定名进表；默认滤掉普通英文词，--all-words 看全表
<PFX> -m ainiee_translate.batch split "$WORK/work/cache.json" --target 300 --out-dir "$WORK/work/par" --context 20   # 按章节边界分组 → grp_N_src.json + grp_N_ctx.json（前 20 段只读上下文）
<PFX> -m ainiee_translate.batch bundle "$WORK/work/cache.json" "$WORK/work/par"/grp_*_src.json --include "$WORK/work/user_prompt.md"   # 每组一个 bundle_N.md：交付约定 + 规则卡 + 本组词汇表 TSV + 前文 + 原文
#   … subagent 读一次 bundle_N.md，一次 Write 写出 trans_N.jsonl + newterms_N.txt（`原文<TAB>译法`）…
<PFX> -m ainiee_translate.batch validate "$WORK/work/par/grp_1_src.json" "$WORK/work/par/trans_1.jsonl" --cache "$WORK/work/cache.json"   # 索引齐全/无空译/标记成对（认 decisions.json 的例外）；不过只重派那一组
<PFX> -m ainiee_translate.glossary merge-newterms --locked "$WORK/work/glossary.locked.json" "$WORK/work/par"/newterms_*.txt   # 预览：各组自定译法；同一原文两组译法不同、或与表内已有译法不同 → CONFLICT，写回前统一
<PFX> -m ainiee_translate.batch write "$WORK/work/cache.json" "$WORK/work/par"/trans_*.jsonl                 # 一次写回全部
<PFX> -m ainiee_translate.glossary merge-newterms --locked "$WORK/work/glossary.locked.json" "$WORK/work/par"/newterms_*.txt --apply
```

**省 token 的派发方式**：agent 的开销主要是「轮次 × 上下文」——每多一次工具调用就把整段上下文再发一遍。所以让 agent **只读 bundle 一次、只写一次**，校验交给主控；
agent 的最终消息只回段数、新词数和 ≤5 条拿不准的。并行 agent 的 prompt 把共用部分放最前、逐字相同，便于命中 prompt 缓存。

**派子代理一律用 `subagent_type: "ainiee-translate:worker"`**（插件自带，只开 Read/Write/Edit/Bash），`model` 按环节显式传。通用的 general-purpose 每个先背约 72k token 的工具定义和清单，NF6 实测这一项占子代理花费四成；worker 首轮约 8k。插件更新后要新开会话才认得它。Codex 下无此类型，照常 `spawn_agent`。

**唯一铁律：subagent 绝不写 `cache.json`**。subagent 只产出 `trans_N.jsonl` + `newterms_N.txt`，**主控 validate 后一次 `batch write`**。
各 agent 共享 `STYLE_GUIDE.md`（用 `references/style_guide_template.md` 生成，要点从已确认的样章反推）+ 可选 `BOOK_BIBLE.md`
（`references/book_bible_template.md`：译前抽出人物性别/实衔/亲属/舰级等事实，防止跨章一致的事实性错译）+ 本组瘦身词汇表 + `translation_rules.md`。
新实体一律「保留原文 + 记录」，每波收工就 merge-newterms + scan，下一波直接受益。

**Claude Code 下首选 Workflow** 跑 `references/parallel_workflow.js`（translate → validate → 失败重派一次），主控只收一次结果；逐个派 Agent 只在没有 Workflow 时用。完整流程、派发 prompt 模板、模型分层建议见 **`references/parallel_translation.md`**。

---

## 步骤 6：导出成品

```bash
<PFX> -m ainiee_translate.export \
  --cache "$WORK/work/cache.json" \
  --output "$WORK/out/" \
  --input /path/to/book.epub
```

- 使用 AiNiee 的 `FileOutputer` 保留原书结构和富文本标签。
- 输出文件名带 `_translated` 后缀（默认），例如 `book_translated.epub`。PDF 项目输出重排的 `book_translated.epub`（见 [PDF 翻译](references/pdf_workflow.md)）。
- **epub / PDF 项目同时出 `.md` 与 `.txt`**（按书脊顺序；标题 `#`、斜体 `*…*`、粗体 `**…**`、场景分隔 `* * *`），与 EPUB 同名同目录；`--finalize` 时从定稿 EPUB 生成，路径写进报告的 `plain`。只要 EPUB 用 `--plain none`，只要一种用 `--plain md`。单独转换已有 epub：`<PFX> -m ainiee_translate.plain_export book.epub [--formats md,txt]`。
- **定稿**：加 `--finalize [--title …] [--name …] [--deliver /path/CHN/书名.epub]` → 改中文元数据（书名、`zh-CN`、**固定 identifier**，存在 `work/export.json`）、
  检查 XML/链接/锚点、核对每个已译段都在成品里，再复制到交付目录。不再需要每本书自写 finalize 脚本。
- 导出时打印未译段（状态 0、源文非空）计数；`--finalize` 下有未译段即失败并列出段号，确要先出半成品加 `--allow-partial`。
- 某个文件的格式没有 writer（Office 转换且未设 `AINIEE_REPO`）时，不再静默跳过：报出文件名、退出码 1。

---

## 步骤 6.5：润色（可选）

若当前模块带非空的 `polish_prompt.md`（已随加载落到 `work/`），可对已译文本做润色 pass：状态 TRANSLATED→POLISHED，可断点续跑；导出读 `final_text`，自动采用润色后的文本。模块无润色提示词则跳过本步。

循环直到 `batch read-translated` 返回 `[]`：
1. `<PFX> -m ainiee_translate.batch read-translated work/cache.json --size 100` → `{text_index, source_text, translated_text}` 数组。
2. agent 按 `work/polish_prompt.md` + 锁定词汇表 + `work/AUTHOR_STYLE.md`（若有；润色不能把作者特征改没）润色每段（**逐行 1:1、保留标记、人名/术语依词汇表**），写 `work/polished_NNN.json`（`{text_index, polished_text}`）。
3. `<PFX> -m ainiee_translate.polish write work/cache.json work/polished_NNN.json`（写回并置 POLISHED；同样过闸门，接受多文件与 JSONL）。

**润色也能并行**（大书）：`batch split --stage polish --out-dir work/par` 把已译段按章切组，组文件带 `translated_text`；每个 subagent 边润边 append `par/polished_N.jsonl`（`{text_index, polished_text}`）；`batch validate grp_N_src.json polished_N.jsonl` 验收；`polish write work/cache.json work/par/polished_*.jsonl` 一次写回。`progress` 读到 `par/_stage.json` 里的 `polish` 会显示翻译/润色两条进度条，组状态 `written` = 全部已置 POLISHED。

---

## 步骤 7：验证残留规则违规

```bash
<PFX> -m ainiee_translate.verify \
  "$WORK/work/cache.json" \
  "$WORK/work/glossary.locked.json"
```

默认每个问题一行（段号 / 类型 / 详情），总数打到 stderr；`--json` 输出纯 JSON，`--out` 另存全文，`--baseline FILE` 隐藏已复核过的误报（`--write-baseline` 存当前清单）。
头衔+人名（`Elder Maren` → `Maren 长老`）、`Arden of Vel`、助动词 `Will you…`、首字下沉拆开的名字（`<b>O</b>ssa`）都不算丢名。三类检测：

- `empty_translation`：源段有内容但译文为空（漏译）。
- `name_not_preserved`：源段含锁定表英文人名但译文中该名消失（人名汉化）。
- `term_missing`：源段含锁定表 `terms` 里带 `dst` 的术语，译文里却找不到它的任一译法（`airship`→飞艇，某段写成「飞船」）。较长的术语先认领其所在片段（`Arden of Vel` 不再算一次 `Vel`）；全小写的通名不分大小写、认复数 -s；`dst` 可写 `飞艇/飞船` 列出可接受的译法；`category` 为 rank/title/role 的不查（军衔按人而定）；`keep_source` 的归 `name` 类检查。合理的代词替代、省略会误报，复核后放进 `--baseline`。

verify 检查**已译（status 1）和已润色（status 2）**两类段（润色文本就存在 `translated_text`）。修正一律用 `batch apply`（按段保住原状态，可只给 `patches`），重新跑 verify，直到无问题。

### ⚠️ verify 的局限：为什么「verify 干净」≠「没有翻译错误」

verify 是**词汇表执行器**，不是**发现器**。它只能发现「锁定表里登记过的人名」消失的情况，因此天然漏掉下面这些（实战中绝大多数漏网错误都属于此）：

1. **词汇表覆盖不全（头号原因）**：verify 只查 `glossary.locked.json` 的 `characters` 和带 `dst` 的 `terms`。**没进表的名字它根本不知道要查**——配角、地名、舰名，尤其当词汇表是从「上一本书」或 AiNiee 分析缓存里种出来、没针对当前书补全时。一份「2 个问题」的干净报告，往往只是因为表里恰好只有 2 个相关名字。→ **对策：词汇表必须随当前书补全**（见下方 `scan` 发现流程）。
2. **整段成员检查，漏「同段对错并存」**：若同一段里某名字一处保留英文、另一处被音译（例：`Hale 看着…后来黑尔离开`），verify 看到「Hale 在」就不报。
3. **「全程音译」的名字无信号**：若某名字在**全书每一处**都被音译（例 `Tamsin→塔姆辛`、`Orvane→奥尔万`），它从没以英文出现过，"时而对时而错"的不一致信号为零。
4. **区分不了「音译错误」与「合理代词省略 / 合法意译」**：补全词汇表后，那些把名字合理处理成「他/她」的段会被误报；`Avalon→阿瓦隆` 这种合法意译它也无法识别。
5. **完全不覆盖的错误类型**：①「张冠李戴」——表外名字被换成**别的**名字（`Pell→萨姆`、`Brask→Vic`）；② **丢空格的粘连词**漏进译文（`thenaiskosfragment`；epub 解析器那批已修，见 `repair`）；③ 整句**未翻译的英文残留**留在译文里；④ 模型**幻觉插入**的短乱码（顶替源文的 `Lt`/`Vic`）。

### 步骤 7+：用 `scan` 发现词汇表缺口与解析瑕疵（补 verify 盲区）

```bash
<PFX> -m ainiee_translate.scan \
  "$WORK/work/cache.json" \
  --locked "$WORK/work/glossary.locked.json" \
  --mode all        # all | discover | terms | strays | merges | pending
```

默认只打每类前 15 条（`--top`），`--json` / `--out` 拿全文。`pending` 见步骤 5+（开译前找新词）。

- `discover`：找**不在词汇表、原文有但译文中消失**的专名（语言无关、不依赖词汇表、逐出现处、覆盖 status 1+2）。
  - `inconsistent`（**高置信，优先处理**）：同名时而保留英文、时而消失——单点滑落 / 同段对错并存（如 Rio Grande、Hale）。
  - `never_preserved`（**需人眼判断**）：从不以英文出现，含「全程被音译的真名」（Tamsin→塔姆辛、Orvane→奥尔万）与「合法意译的术语」（Avalon→阿瓦隆）两类混在一起。
- `terms`：**反向漏译**——词汇表里有中文译名（`dst`、非 `keep_source`）的术语，却在个别段被留成了英文（`Coastguard`→海岸警卫队 全书都译了、唯独某段漏成 "Coastguard"）。
- `strays`：**模型幻觉插入**——译文里出现、但该段原文里没有的英文 token（凭空写出的错名 `Vic`/`Sam`/`Sef`、顶替"the guard"的 `Lt`）。是**复查列表非合格门**：含一贯保留的外星术语，需人眼筛；真信号是无来由的短错名。
- `merges`：原文里**超长 Latin 串或 camelCase 跳变**的丢空格粘连词（`thenaiskosfragment`、`speciesDraco`、`TheAlexandria`）；默认 ≥18 字母或 camelCase（普通长词如 uncomfortable 不再上榜），调小 `--min-merge-len` 可挖更短的。
  - ⚠️ 这类粘连的**主因**曾是 epub 解析器逐片段 strip（`her <i>blade</i> fell` → `herbladefell`），已在解析层修复。新解析的项目里 `merges` 命中数应大幅下降；**存量项目**先跑 `repair --apply` 再看，剩下的才是源书本身的排版缺陷。

### 步骤 7++：`audit` 机械体检与 `glossary lint`

```bash
<PFX> -m ainiee_translate.audit "$WORK/work/cache.json" --out "$WORK/work/audit.json"      # 空译/标记不匹配（硬伤，认 decisions.json 的段级例外）+ 半角标点/「」/…/本书 lint 规则（警告）；默认每类一行
<PFX> -m ainiee_translate.glossary lint --locked "$WORK/work/glossary.locked.json"         # alias 带头衔（verify 假阳性源）、两人共用同一 alias（都写了 note 则放行）、recognition_only 与 aliases 重叠、同姓角色、重复（无 note）/缺译名的术语、重复 id
```

`same_source_diff`（硬伤，只在 `audit` 里查）：原文去掉 `<i>/<b>`、`⟦n⟧` 和空白后相同、且不短于 40 字的段，译文不一致——典型是对抗审各组、Codex 审各改各的（ENT：时间地点行 5 处 5 种写法）。输出逐组列出各写法与段号；选定一版后用 `batch apply --source editor` 写到每个段号。章名、短对白不查，目录/ncx 用 `cache fill-dupes`。
`audit` 与 `batch write` 闸门用同一套逐段检查，所以正常写入的项目 `empty`/`tag_mismatch` 应为 0（`tag_mismatch` 含标记反序 / 交叉嵌套，老数据里可能查出来）；警告类按段号抽查。
`glossary lint` 的 `alias_has_title`（如 `Admiral Hollis`）会让 verify 在头衔被翻译的每一处都误报，`alias_collides`（`Ashby` 同时挂在 Owen Ashby 与 Tom Ashby 下）说明清洗时把两个人并了——改表再 verify。

**推荐校对闭环**：`verify`（清掉表内硬伤）→ `audit`（机械硬伤与风格）→ `glossary lint`（表结构）→ `scan --mode all`（`discover`→`inconsistent` 全改、`never_preserved` 挑真名；`terms`→补回被漏成英文的术语；`strays`→揪幻觉错名；`merges`→收粘连词）→ **把确认的真名/地名补进 `glossary.locked.json` 的 `characters`，保留英文的通名补进 `terms`（`keep_source:true`），有中文译名的术语进 `terms`（带 `dst`）** → 再 `verify`（这下表全了，能守住；忽略代词省略类误报）。改已有译文一律用 `batch apply`（保住状态、记来源）。

> 经验：写自查脚本做名字比对时，先归一化撇号（弯/直撇号 `'`/`'` 统一），否则 `D'Arcy`、`Hank's`、`O'Brien` 会因撇号不同被误判为「消失」。verify/scan 内部已统一处理。

## 步骤 7.5：对抗性审核（可选，去 AI 味 + 抓润色漏掉的误译）

润色只改表达，且同一个模型自审漏得多（试点书实测：Sonnet 润色后人工逐句校 4 章仍抓出 ~80 段，几乎全是词法/搭配层与真误译）。
本步先让 **Blind Reader** 只读中文、像读者一样标出读着别扭的地方（`review blind` / `review hints`），再把**找问题**（Reviewer，带源文逐条落实 flag，句式病整句重写）和**否决问题**（Challenger，奖励精度，但读者绊过的地方不许以「原译可通／偏好」否决）拆给互不通气的 Opus 实例，另加一个只读术语清单的
Consistency auditor；主控只跑机械闸门：`review pre`（`offending` 恰好一次、红线改动即拒、定稿术语只加不删、`<i>/<b>` 成对、
不动拉丁 token）→ `review final`（合并 verdicts：A 误译/B 硬伤自动进 `apply_X.json` → `batch apply`；C 翻译腔/D 不一致进 `review_ALL.md`
给用户勾选 → `review pick`）。分类标准与十二条 AI 味清单在 `references/review_taxonomy.md`，三份 prompt 在 `references/review_prompts.md`，
协议、`config.json` 红线格式、先在人工校过的章节上做基准打分（`review benchmark/score`，判定门召回 ≥60% 且精度 ≥80%）见
[`references/adversarial_review.md`](references/adversarial_review.md)。斜杠命令 `/ainiee-translate:review <起-止段号>`。

**开工前**：全书性的译法政策（种族名音译与否、集体智慧体代词、军衔体系、外语短句）按 `references/book_bible_template.md` §5
一次问清并落进机械规则——审完再定就是全书返工。**省 token**：`review rules` 给每组切词汇表/裁定；`review segs --mode slim`
（v1.23 起 A/B/C 全部送 Challenger，不再按盲读标记放行）；Reviewer 直接写 JSONL、跑 `review check` 自检；派发滚动进行，完成一个补一个；前几组后 `review stats` 复核否决率。
**Claude Code 下用 Workflow 编排审校主流程**：prompt 写好后调用 Workflow 跑 `references/adversarial_workflow.js`（盲读+对读 → Reviewer → 闸门 → Challenger 逐组流水，最后 Consistency），主控只收一次结果；返回的 `failed` 非空（产物文件缺或没写完）就先补跑，不进 final。主控逐个派 agent 时每次回报都要重读整段主会话（NF6 实测 91 次回报约 $13，审到一半还触发了上下文压缩）。Codex 下照常逐个派。

```bash
<PFX> -m ainiee_translate.batch split "$WORK/work/cache.json" --stage review --range 438-719 --target 200 --prefix g --out-dir "$WORK/work/review/groups" --context 3
<PFX> -m ainiee_translate.review rules "$WORK/work/cache.json" g1 g2          # → rules_gN.json（agent 读它，不读整份 EXAMPLES）
<PFX> -m ainiee_translate.review blind "$WORK/work/cache.json" g1 g2
# … Blind Reader ×N（Opus，只读中文）→ flags_gN.jsonl …
# … Pair Reader ×N → read_gN.jsonl（只写问题 + 结束行）…
# … Reviewer ×N（Opus）：第 0 步 `review bundle <cache> gN --role reviewer`（内部跑 hints + coverage，拼 1–3 个读一次的文件）
#     → 一次 Write 出 findings_gN.jsonl，跑 `review check <cache> gN` 到 OK …
# … Challenger ×N：第 0 步 `review bundle <cache> gN --role challenger`（内部跑 pre + segs --mode slim）
#     → verdicts_gN.jsonl，跑 `review check <cache> gN --verdicts` 到 OK …
# … Consistency ×1：第 0 步 `review inventory <cache> --range 438-719` → findings_D.jsonl …
<PFX> -m ainiee_translate.review artifacts "$WORK/work/cache.json" g1 g2 D    # 产物是否真的齐；退出码 1 就补派列出的角色
<PFX> -m ainiee_translate.review stats "$WORK/work/cache.json" g1 g2           # → stats.md：各格否决率，>2% 的移回送审
# … 有 Codex 时：Challenger 之后做双判协商（`ainiee_translate.dual`，见 references/dual_review.md）→ verdicts_gN.dual.jsonl，
#     final 以它为准、双方一致的 C/D 也写回，写回用 --source dual …
<PFX> -m ainiee_translate.review final "$WORK/work/cache.json" g1 g2 D
<PFX> -m ainiee_translate.batch apply "$WORK/work/cache.json" "$WORK/work/review"/apply_g*.json --source adversarial
<PFX> -m ainiee_translate.review merge "$WORK/work/cache.json" g1 g2 D        # → review_ALL.md 给用户
<PFX> -m ainiee_translate.review pick "$WORK/work/cache.json" g1 g2 D --min-sev 2 --exclude g1-041   # 「严重度 2 以上全改，除了 g1-041」
<PFX> -m ainiee_translate.batch apply "$WORK/work/cache.json" "$WORK/work/review"/apply_pick.json --source user
<PFX> -m ainiee_translate.audit "$WORK/work/cache.json"     # 每次写回（apply / pick / Codex）后复查：same_source_diff 必须为 0
```

**第二轮及以后加 `--run <名>`**（如 `--run ch11-end`）：本轮文件进 `review/<名>/`，`config.json`/`EXAMPLES.md` 仍用根目录共享的，不会与上一轮的 g1… 撞名。
**双判协商（Opus × Codex）**：每条修改由两个模型族判断、协商到一致才写回，Codex 提的修改也走同一套（`dual merge --proposer codex`）。第一轮写回后必做「定稿对读」：Codex 在定稿上独立找问题（`dual read-pack` / `read-collect`），再走同一套协商。流程、轮数上限与裁定规则见 [`references/dual_review.md`](references/dual_review.md)；模块 `module.json` 可带 `lint` 规则，加载时并入本书 `decisions.json`，审前用 `audit` 清掉命中。
**外部审校**（Codex、人工）：`review import cache.json their.jsonl --group x --source codex` 把对方的 `{text_index, offending|current, proposed|fix, severity, reason}`
转成 findings，走同一个 `pre` 闸门（offending 必须在**当前**译文里恰好一次，所以对方读的是旧快照也不会误写）。组名可带 `-`/`_`（`--group codex-1`）。交接格式见 `references/external_review.md`。
**意义审（双模型）**：`cache dump --range A-B --out seg.json` 给两个不同模型族的审校 → 各自 `opus_X.jsonl` / `fable_X.jsonl`（`{i, cat, sev, issue, fix}`）
→ `review dual-merge cache.json opus_*.jsonl fable_*.jsonl --out fix_input.json`（两家都报的段排前）→ 编辑 agent 输出 `{text_index, patches:[[旧,新]…], reason}`
→ `batch apply … --source dual`。模板 `references/review_workflow.js`。

---

## 附录 A：命令速查

```bash
# 路径变量（每次新终端）
export SKILL_DIR=~/.claude/skills/ainiee-translate
export AINIEE_PY=~/.venvs/ainiee-translate/bin/python   # venv with: msgspec bs4 lxml rich openpyxl polib python-pptx chardet pymupdf
export WORK=~/my-book
# 可选：export AINIEE_REPO=/path/to/AiNiee   # 仅 Office 回退

# 命令前缀
PFX="PYTHONPATH=$SKILL_DIR/scripts $AINIEE_PY"

# 解析
$PFX -m ainiee_translate.parse --input book.epub --type AutoType --out "$WORK/work/cache.json"   # 已有译文的 cache 拒绝覆盖（--force 先备份）
$PFX -m ainiee_translate.scope "$WORK/work/cache.json" [--apply] [--keep ID…] [--drop ID…]   # 只译正文 + Historian's Note

# 词汇表
$PFX -m ainiee_translate.glossary --config "<config.json>" --out "$WORK/work/glossary.locked.json"

# 用户自定义提示词（汇总 AiNiee 配置里的自定义提示词）
$PFX -m ainiee_translate.prompt --config "~/Library/Application Support/AiNiee/config.json" --out work/user_prompt.md

# 批次读取
$PFX -m ainiee_translate.batch read "$WORK/work/cache.json" --size 100

# 批次写回（只写未译段；整段重译加 --overwrite）/ 修正写回（保状态、可 patches、记来源）
$PFX -m ainiee_translate.batch write "$WORK/work/cache.json" "$WORK/work/translations_001.json"
$PFX -m ainiee_translate.batch apply "$WORK/work/cache.json" fixes.jsonl --source codex

# 缓存查询与小修（不用再手写脚本）
$PFX -m ainiee_translate.cache stats|show|dump|set-status|fill-dupes "$WORK/work/cache.json" …

# 项目状态：定口径 / 原文笔误 / 标记例外 / 本书 lint / 规则卡
$PFX -m ainiee_translate.state settle|errata|tag-exception|lint-rule|card|show "$WORK/work/cache.json" …

# 导出
$PFX -m ainiee_translate.export --cache "$WORK/work/cache.json" --output "$WORK/out/" --input book.epub [--finalize [--allow-partial] --deliver …] [--plain md,txt|none]
$PFX -m ainiee_translate.parse --input book.pdf [--pdf-backend mineru --mineru-dir DIR] --out "$WORK/work/cache.json"
$PFX -m ainiee_translate.plain_export book.epub [--formats md,txt]

# 验证
$PFX -m ainiee_translate.verify "$WORK/work/cache.json" "$WORK/work/glossary.locked.json" [--baseline known.json] [--json]

# 修复存量项目的行内标记与空格（旧版解析出的 cache.json；预览去掉 --apply）
$PFX -m ainiee_translate.repair "$WORK/work/cache.json" --apply

# 发现（补 verify 盲区：表外被音译/丢失的专名 + 术语漏译 + 幻觉错名 + 粘连词）
$PFX -m ainiee_translate.scan "$WORK/work/cache.json" --locked "$WORK/work/glossary.locked.json" --mode all   # 或 --mode pending（开译前新词）

# 续翻/补章：从已译段抽专名先例表给并行 agent 对齐
$PFX -m ainiee_translate.precedents "$WORK/work/cache.json" --for "$WORK/work/par"/grp_*_src.json --locked "$WORK/work/glossary.locked.json" --out "$WORK/work/BOOK_BIBLE.md"

# 机械体检 / 词汇表结构检查 / 并入并行 agent 记录的新词
$PFX -m ainiee_translate.audit "$WORK/work/cache.json" --out "$WORK/work/audit.json"
$PFX -m ainiee_translate.glossary lint --locked "$WORK/work/glossary.locked.json"
$PFX -m ainiee_translate.glossary merge-newterms --locked "$WORK/work/glossary.locked.json" "$WORK/work/par"/newterms_*.txt --apply

# 进度面板（多 agent 时每组一行；--watch 在另一个终端分屏跑，--line 给 statusline）
$PFX -m ainiee_translate.progress "$WORK/work/cache.json" --once
$PFX -m ainiee_translate.progress "$WORK/work/cache.json" --watch

# 并行翻译：分组 / 瘦身词汇表 / 验收 / 一次写回多组（详见 references/parallel_translation.md）
$PFX -m ainiee_translate.batch split "$WORK/work/cache.json" --target 300 --out-dir "$WORK/work/par" --context 20
$PFX -m ainiee_translate.batch bundle "$WORK/work/cache.json" "$WORK/work/par"/grp_*_src.json --include "$WORK/work/user_prompt.md"
$PFX -m ainiee_translate.glossary filter --locked "$WORK/work/glossary.locked.json" --for "$WORK/work/par/grp_1_src.json" --out "$WORK/work/par/g_1.json"
$PFX -m ainiee_translate.batch validate "$WORK/work/par/grp_1_src.json" "$WORK/work/par/trans_1.jsonl"
$PFX -m ainiee_translate.batch write "$WORK/work/cache.json" "$WORK/work/par"/trans_*.jsonl

# 对抗性审核：切组 / 闸门 / 抽段 / 术语清单 / 合并 verdicts / 过目表 / 勾选 / 基准打分 / 留痕（详见 references/adversarial_review.md）
$PFX -m ainiee_translate.batch split "$WORK/work/cache.json" --stage review --range 438-719 --prefix g --out-dir "$WORK/work/review/groups" --context 3
$PFX -m ainiee_translate.review rules|blind|hints|coverage|artifacts|bundle [--strict] --role reviewer|challenger|check [--verdicts]|pre|segs [--mode slim|--tier]|final|merge|pick|inventory|stats|benchmark|score|log|ledger|import "$WORK/work/cache.json" [--run R] …
$PFX -m ainiee_translate.review dual-merge "$WORK/work/cache.json" opus_*.jsonl fable_*.jsonl --out fix_input.json
```

---

## 附录 B：常见问题

**Q: `parse` / `import` 报 `ModuleNotFoundError`（bs4 / lxml / openpyxl / polib / pptx）？**
A: 缺依赖。在 `$AINIEE_PY` 的 venv 里 `pip install msgspec beautifulsoup4 lxml rich openpyxl polib python-pptx chardet pymupdf`，并确认 `PYTHONPATH` 指向 `$SKILL_DIR/scripts`。不再需要 `AINIEE_REPO`（仅 Office 回退才设）。

**Q: `batch read` 返回空数组 `[]`？**
A: 所有段落均已翻译完毕（`translation_status = TRANSLATED`），可以进行导出步骤。

**Q: 导出后 epub 没有内容？**
A: 检查 `cache.json` 中是否有 `translation_status = 1` 的段落（即已译段）。可用 `batch read` 确认剩余未译数量。

**Q: 如何重做某段译文？**
A: 改几处用 `batch apply`（`{text_index, translated_text}` 或 `patches`，保住状态、可 `--source` 记来源）；整段重译后用 `batch write --overwrite` 写回（状态回到 TRANSLATED）。不带 `--overwrite` 的 `batch write` 会以 `already_translated` / `already_polished` 拒收已有译文的段。

**Q: 如何跳过不需要翻译的段落（如纯数字章节号）？**
A: 在 `translations.json` 中将 `translated_text` 设为源文原样，或在生成时 agent 判断后直接复制源文。

**Q: `verify` 报 0 问题，但书里明明还有人名被音译 / 错译，为什么？**
A: verify 只执行**锁定表里登记过的**人名，且无法识别张冠李戴、粘连词、未译残留、幻觉插入。「0 问题」常常只说明表内名字没丢。用 `scan --mode all` 发现表外被音译/丢失的专名（`discover`）、被漏译成英文的术语（`terms`）、幻觉错名（`strays`）、粘连词（`merges`），**把确认的真名补进词汇表后再 verify**。详见步骤 7「verify 的局限」。

---

## 附录 C：斜杠命令（菜单）

安装为插件后，所有操作都可用 `/ainiee-translate:<命令>` 完成（`/` 选择器即菜单，或 `/ainiee-translate:menu` 看清单）：

| 命令 | 作用 |
|------|------|
| `menu` | 显示命令菜单 |
| `translate <输入> [模块]` | 端到端翻译（解析→词汇表→翻译→导出→校验）|
| `import-profile <profile.json> <模块>` | 导入 AiNiee profile 为模块 |
| `module list\|show\|create\|load …` | 管理模块 |
| `gen-prompt translate\|polish [模块]` | 让 agent 起草翻译/润色提示词 |
| `switch-prompt [模块]` / `show-prompt [模块]` | 切换 / 查看模块 |
| `polish [批大小]` | 润色 pass |
| `repair` | 修复存量 epub 项目的行内标记与空格（旧解析器遗留）|
| `glossary` / `export <输入>` / `verify` / `status` | 词汇表 / 导出 / 校验 / 状态 |
| `scan [discover\|terms\|strays\|merges\|all]` | 补 verify 盲区：表外被音译/丢失的专名(`discover`)、被漏译成英文的术语(`terms`)、幻觉插入的错名(`strays`)、粘连词(`merges`)|
| `audit [--allow-tag-mismatch]` | 机械体检：空译/标记不匹配（硬伤）+ 半角标点/「」/长度比等风格警告 |
| `progress [--line\|--json]` | 进度面板：全书进度 + 每个并行组的 running/stalled/ready/needs_fix/written |
| `review <起-止段号> [--target 200]` | 对抗性审核：Reviewer 找问题 → 机械闸门 → Challenger 否决 → A/B 自动写回、C/D 给用户过目（去 AI 味 + 抓误译）|

命令脚本路径用 `${CLAUDE_PLUGIN_ROOT}/skills/ainiee-translate/scripts`，并需用户设好 `AINIEE_PY`（`AINIEE_REPO` 仅 Office 回退才需要）。

---

## 附录 D：实时进度（`progress`）

翻译进度在磁盘上是可观测的：`cache.json` 的状态计数在每次 `batch write` 后变化；并行时每个 subagent 边译边 append 的 `par/trans_N.jsonl` 行数就是该组的实时进度；`apply_writeback` 每次写回都往 `work/progress.jsonl` 追加一条事件。`progress` 模块只读这些文件：

```bash
<PFX> -m ainiee_translate.progress work/cache.json --watch     # 另开终端分屏：rich 实时面板，2 秒刷新
<PFX> -m ainiee_translate.progress work/cache.json --once      # 渲染一次（斜杠命令 /ainiee-translate:progress 就是它）
<PFX> -m ainiee_translate.progress work/cache.json --line      # 一行摘要：📖 The Long Road 2391/2507 (95%) · ▶3 18/24 ▶4 25/25 · ✓1,2 · 4.1/min
<PFX> -m ainiee_translate.progress work/cache.json --json      # 完整快照（--out FILE 写文件）
<PFX> -m ainiee_translate.progress work/cache.json --serve 8765 --open   # 本地网页看板：任何浏览器、Claude Code Desktop 都能开，2 秒轮询
```

每组状态：`running`（jsonl 在长）→ `ready`（条数够且无空译/标记问题，可 `batch write`）或 `needs_fix`；jsonl 超过 `--stall` 秒（默认 180）没动就标 `stalled`；写回后变 `written`。面板底部给速率、剩余段的 ETA、卡死与可写回的组。**润色阶段**（`split --stage polish` 产生的 `par/_stage.json`）：顶部多一条润色进度条，组文件**只**认 `polished_N.jsonl`（翻译阶段留下的 `trans_N.jsonl` 不算），`written` 指全部已置 POLISHED。面板只列 `_stage.json` 记的本轮分组，上一轮切剩的 `grp_*_src.json` 不显示；`--prefix` 的组名（`g1`…）照常识别。

**Claude Code Desktop / 手机**（无终端分屏时）两条路：
1. `--serve`：本地 stdlib 服务，浏览器打开 `http://127.0.0.1:8765/`，与 `--watch` 同一份快照、真实时；Desktop 里点链接即可。
2. **Artifact 看板**（云端、可分享、手机能看）：一个声明了 `db` 能力的 Artifact 页面订阅文档 `progress/current`。主控 agent 每收到一组完成通知或每波写回后执行
   `progress --json --out work/progress_snapshot.json`，再用 Artifact 工具 `write_db`（`db_op: set`，`collection: progress`，`doc_id: current`，`file_path` 指向该文件）推送；页面实时刷新。粒度是「组完成 / 每波」，不是 2 秒——中途要更细就让主控定时推。看板页面源码在 `references/progress_artifact.html`，任何账号都能用它重新发布一份。

**statusline 接入**：`--watch` 与 `--line` 都会把一行摘要写到 `~/.ainiee-translate/progress.line`；在 statusline 脚本里加几行「文件存在且 5 分钟内更新过就拼进状态栏」，会话底栏就常驻进度，不用切窗口。示例（macOS `stat -f %m`）：

```bash
pl="$HOME/.ainiee-translate/progress.line"
if [ -f "$pl" ] && [ $(( $(date +%s) - $(stat -f %m "$pl" 2>/dev/null || echo 0) )) -lt 300 ]; then
  line+=" | $(head -c 200 "$pl")"
fi
```
