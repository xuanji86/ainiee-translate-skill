---
description: 对抗性审核（盲读 + 对读 → Reviewer → 机械闸门 → Challenger × Codex 双判协商；双方一致才写回；写回后 Codex 再对读定稿），去 AI 味 + 抓误译漏译
argument-hint: <起-止段号> [--target 200] [--benchmark <校对前备份>]
allowed-tools: Bash, Read, Write, Agent
context: fork
---
对 `work/cache.json` 的已译/已润色段跑一轮对抗性审核。范围 `$1`（必填，如 `438-719`；全书给 `1-<总段数>`），每组 `--target` 段（默认 200）。协议与闸门见技能 `references/adversarial_review.md`，各角色 prompt 见 `references/review_prompts.md`，分类见 `references/review_taxonomy.md`。

- **只有主控写 cache.json**；subagent 只写 `$REV` 下自己的文件。
- 角色都用 **Opus**，各是不同实例。同时最多 5 个在跑，完成一个补一个，某组落地就推进它的下一步。每个 agent 收齐后记一笔：`R log $C --stage <角色> --group gN --model <模型> --agent <名> --file <产物>`。
- 简写：`<PFX>` = `PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/skills/ainiee-translate/scripts" "${AINIEE_PY:?}"`；`R` = `<PFX> -m ainiee_translate.review`；`C` = `work/cache.json`；`G` = 全部组名 `g1 g2 …`；`REV` = `work/review`。第二轮起每条 `R` 命令加 `--run <名>`，`REV` = `work/review/<名>`（`config.json`、`EXAMPLES.md`、`read_ok.json` 仍在根目录）。

1. **准备**。`<PFX> -m ainiee_translate.state card $C --range $1` 看本范围已定的口径。`work/review/config.json` 不存在就按 adversarial_review.md 的格式写一份（没有裁定过的写法只留 `glossary_settled`）。全书性译法（种族名、集体智慧体代词、军衔体系、外语短句）按 `references/book_bible_template.md` §5 先问清用户。再跑一遍 `audit`：命中 `rule:`（模块/本书的 lint 规则）的段先用脚本全书改掉（`batch apply --source editor`），别留给审校去争。
2. **切组**。
   ```bash
   <PFX> -m ainiee_translate.batch split $C --stage review --range $1 --target 200 --prefix g --out-dir $REV/groups --context 3
   R rules $C G              # → rules_gN.json：各角色读它，不读整份 EXAMPLES.md
   R blind $C G              # → groups/blind_gN.json：只含中文
   R coverage $C G --todo    # → groups/read_gN.json：待对读的段，清单为空的组不派 Pair Reader
   ```
3. **盲读 + 对读**（同一波）。每组一个 Blind Reader → `flags_gN.jsonl`；一个 Pair Reader → `read_gN.jsonl`，只写有问题的段，末尾一行结束行（没有它 = 没读完）。盲读只标 severity 2/3。
4. **Reviewer**。每组一个。第 0 步跑 `R bundle $C gN --role reviewer`：它先跑 `hints`（→ `hints_gN.json`）和 `coverage gN`（→ `pairs_gN.json`；没写完或引文不对打印 WARN，加 `--strict` 则缺产物时打印 `MISSING` 并拒绝，先补派），再把 prompt、规则、红线、待审段（每段下挂盲读 FLAG 与对读 PAIR）拼成 1–3 个 `bundle_reviewer_gN*.md`。Reviewer 一轮并行读完，一次 Write 出 `findings_gN.jsonl`，跑 `R check $C gN` 到 OK。
5. **Challenger**。每组一个，Reviewer 落地就派。第 0 步跑 `R bundle $C gN --role challenger`：先跑 `pre`（→ `findings_gN.pre.jsonl` / `rejected_gN.jsonl`）和 `segs --mode slim`（→ `challenge_gN.jsonl`；A/B/C 全部送审，没有自动放行），再拼 bundle；打印 `NOTHING_TO_CHALLENGE` 就不用审。Challenger 一次 Write 出 `verdicts_gN.jsonl`，跑 `R check $C gN --verdicts` 到 OK（读者绊过的 B/C 不许以「原译可通／偏好」否决）。
5b. **Codex 双判与协商**（有 Codex 时默认做，见 `references/dual_review.md`）。Challenger 落地的组：`dual judge-pack` → `dual run-codex``--model <最新旗舰>`（思考强度默认 high；后台跑，等通知）→ `dual merge` → 轮流 `neg-pack`/`neg-collect`（Codex 用 `run-codex`，Opus 用 `references/dual_workflow.js`）直到 open=0 → `dual finish` → `verdicts_gN.dual.jsonl`。
6. **Consistency auditor**。全部 Reviewer 落地后全书一个：第 0 步 `R inventory $C --range $1`（→ `inventory.json`），读它 → `findings_D.jsonl`。前 3–5 组收齐后 `R stats $C G` → `stats.md`，哪一格否决率 >2% 就把它移回送审。
7. **终闸门与写回**。先 `R artifacts $C G D`：各组产物按文件核对，退出码 1 就补派它列出的角色，不进 final。
   ```bash
   R pre $C $REV/findings_D.jsonl
   R final $C G D            # → apply_gN.json（A/B；做了 5b 的组含双方一致的 C/D）+ review_gN.md（其余）
   <PFX> -m ainiee_translate.batch apply $C $REV/apply_gN.json --source dual   # 做了 5b；没做的组用 --source adversarial
   R log $C --stage apply --group gN --file $REV/apply_gN.meta.json
   R coverage $C G           # unanswered = 对读报了问题、却没有任何 finding 的段
   R merge $C G D            # → review_ALL.md
   ```
   再跑 `verify` / `audit` / `scan --mode strays`，与审核前比对无新增，然后 `/ainiee-translate:export`。
   `audit` 的 `same_source_diff` 必须为 0：原文相同（≥40 字，去标记和空白）的段被不同审核组改成了不同译文。每组选定一版（拿不准就列给用户），`batch apply --source editor` 写到该组每个段号。第 8 步 pick 写回后、外部审写回后各再跑一次。
7b. **定稿对读**（有 Codex 时必做，见 `references/dual_review.md`）。第 7 步写回后 `dual read-pack` → `dual run-codex` → `dual read-collect` → 一个 Opus Challenger 审 `cx` 组 → `dual merge --proposer codex cx` → 协商 → `finish` → `final` → `batch apply --source dual` → `audit`。
8. **过目**。把 `review_ALL.md`、自动写回了哪些 id、`coverage.json` 的合计和 `unanswered` 交给用户。用户点名要改的：`R pick $C G D --ids …`（或 `--min-sev 2 --exclude X`）→ `apply_pick.json` → `batch apply … --source user`。用户说改坏的：写一条反向 apply 回退，并 `R log $C --stage revert`。

可选 `--benchmark <校对前备份>`：先在人工校对过的章节上打分（`batch split --stage review` 切该备份 + `R benchmark` + 跑 b 组 + `R score`），召回（剔除泄露段）≥60% 且 Challenger 精度 ≥80% 再铺其余章节。
