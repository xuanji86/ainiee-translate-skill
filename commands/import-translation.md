---
description: 导入用户自译稿（整本 txt/md）——按章对齐、Sonnet worker 逐组原样搬运并补斜体，机械检查后写进工程
argument-hint: <用户译稿.txt> [项目目录]
allowed-tools: Bash, Read, Write, Workflow
---
把用户自己译好的整本中文（`$1`，txt 或 md）搬进已解析的工程 `$2/work/cache.json`（不给 `$2` 就用当前项目）。只搬运，不改写；用户没译的段列出来由主控补译。

`<PFX>` = `PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/skills/ainiee-translate/scripts" "${AINIEE_PY:?}"`；`I` = `<PFX> -m ainiee_translate.user_import`；`D` = `$2/work/import`。

做法来自 ENT《人之善行》：纯句级机械对齐会错位串段，不用。按章切开后行级 DP 只出参考 draft，真正的对应由 worker 定，`check` 强制「输出是用户原文的原样片段、用户每行都用上、`<i>/<b>/⟦n⟧` 个数与英文一致」。

1. **前提**：英文底本已 parse（并按需 `scope --apply`），待导入段是未译状态。先备份：`cp $2/work/cache.json $2/work/cache.json.pre_import`。
2. **对齐切组**：
   ```bash
   I align $2/work/cache.json "$1" --out-dir $D      # → groups/gN.{json,md}、gN_zh.txt、auto.json（章名/目录）、problems.json、groups.json
   ```
   看输出：`notes`（目录页重复章名会自动取正文那份）、`problems` 里 `nozh`（英文有、用户稿里找不到的章）和 `unused_zh`（用户稿里对不上英文的章——多半是章名写法认不出，改用户稿的章名行后重跑）。
3. **搬运**：Claude Code 下用 Workflow 跑 `references/import_workflow.js`（args：`groups`=`$D/groups.json` 的内容原样传入、`model`="sonnet"）。每组一个 `ainiee-translate:worker`，一轮并行读完本组的 1–2 个 md（`groups.json` 的 `files`；超过 Read 单次上限会切开），只写 `groups/out_gN.jsonl`，自己跑 `I check $D gN` 到 OK。**不要主控逐个派**：ENT 28 组的回报把主会话唤醒了上百次。Codex 下逐组派，同样的 prompt。
4. **合并写入**：
   ```bash
   I merge $D                                           # 重跑每组 check；去 markdown 星号/分隔线 → final.jsonl + missing.json
   <PFX> -m ainiee_translate.batch write $2/work/cache.json $D/final.jsonl
   ```
   `merge` 退出码 1 = 有组没过 check：修好，或 `--force`（那几组整组进 missing）。
5. **收尾**：`missing.json` 是用户稿里没有的段——主控补译（照常 `batch write`）；worker 回报的 `unsure` 抽查。然后照常 `verify` / `audit`，需要统一术语、空格时用 `batch apply --source editor` 做机械统一，再走 `/ainiee-translate:review`。
