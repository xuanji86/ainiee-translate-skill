# 双判与协商（Opus × Codex，v1.23）

每条审校修改都由**两个模型族**判断，一致才写进书；有分歧就协商，直到一致或到轮数上限。

## 为什么

《小林丸号》（2026-12）先写回 Opus 的修改、事后才让 Codex 审，代价是：
- 写回后的文本又被后续轮次改过，96 条事后判「该改回」的改写原句已不在；两条双方一致的改法被写回保护当作「推翻已有修复」拦下。
- Opus 判 Opus 自己的改写保留 95%，Codex 对同一批 703 条有 318 条不同意——同族自审几乎不提供信息。
- 每轮协商都手写 prompt，字段名各轮不同（stance / ruling / verdict），主控逐轮转换。
- 反复争论的不少是机械规则（引语后接说话人用逗号、曲速 N 级、职衔后置），本该审前用 lint 解决。
- 收敛规则（「能指出对方具体错误才坚持」「一样顺选改动小的」）到第三轮才加，加上后坚持条目从 230 降到 21。

所以：**写回前双判、交叉判（谁提的改法由另一族判）、一种格式、收敛规则第一轮就生效、机械规则审前 lint。**

## 流程

接在 `/ainiee-translate:review` 第 5 步（Challenger）之后、第 7 步（final）之前。`D` = `<PFX> -m ainiee_translate.dual`，参数和 `review` 一样（`<cache> [--run R] G…`）。

```bash
D judge-pack $C G                          # challenge_gN.jsonl → dual/judge_gN.md（给 Codex，与 Challenger 同一批）
D run-codex $REV/dual/judge_g*.md --model <最新旗舰>   # 思考强度默认 high（--effort 改）；后台跑（Bash run_in_background，等完成通知，不要轮询）→ verdicts_gN.codex.jsonl
D merge $C G                               # Opus(verdicts_gN.jsonl) vs Codex → dual/state_gN.json；退出码 1 = 有人没交
# 循环，Codex 先，两边轮流，直到 merge/neg-collect 打印的 open 全为 0：
D neg-pack $C --side codex G               # → dual/neg_codex_r<N>_gN.md
D run-codex $REV/dual/neg_codex_r<N>_g*.md --model <最新旗舰>
D neg-collect $C --side codex G
D neg-pack $C --side opus G                # → dual/neg_opus_r<N>_gN.md，打印路径
#   Workflow(references/dual_workflow.js, {prompts: [上面打印的 md]})，每文件一个 Opus worker
D neg-collect $C --side opus G
D finish $C G                              # → verdicts_gN.dual.jsonl；仍 open 且没到 --max-rounds（默认 4）会拒绝
```

之后照常 `R final $C G D`：有 `verdicts_gN.dual.jsonl` 的组以它为准，**双方一致的 C/D 也直接写回**（不再进过目表）；`latin_change` 的 A 类仍转人工。`merge` 之后没有 `finish` 成功的组，`final` 会拒绝，不会拿 Opus 单方的 verdicts 顶替；放弃双判就删掉 `dual/state_gN.json`。写回用 `batch apply … --source dual`——`dual` 是受保护来源，之后的单方审校不能把它改回去。

- **模型**：`--model` 每本书开审前查清当时的旗舰型号再填；不填用 Codex 自己配置的默认模型。`run-codex` 的可写目录是 `dual/` 的上一层，结论能写到 `review/`。
- **Codex 提的 findings**（`review import --source codex`）：只跑 Opus Challenger，`D merge $C --proposer codex G` 把 finding 本身记为 Codex 的 accept，分歧照样进协商。
- **轮数上限**：到 `--max-rounds` 还没一致，`finish` 按「改动更小者胜」裁定（reject 不改 > accept 原改法 > amend 新改法），在 verdicts 里标 `by: tiebreak`，主控在汇报里列出。
- **neg-collect 报错**（漏答、重复、hold 没给结论）就退回同一侧补交，不要手工改 state。
- prompt 模板在 `references/dual_prompts.md`（JUDGE / NEGOTIATE 两节），改措辞只改那里。

## 定稿对读（写回之后必做，v1.25）

双判只复核别人提的问题，没人提的误译不会被看到。单个读员也不可靠：归乡的已知误译测试里一次约 180 段，Opus 查出 7/46、Codex 11/46；定稿上让 Codex 独立对读，仍找出 44 处、43 处成立。所以第一轮写回后，让 Codex 从头对读定稿：

```bash
D read-pack $C                             # 当前译文按 200 段切 → dual/read_cx-<k>.{txt,md}
D run-codex $REV/dual/read_cx-*.md --model <最新旗舰>    # 后台跑 → dual/read_cx-<k>.jsonl（只写问题 + 结束行）
D read-collect $C                          # → findings_cx.jsonl；有哪一份没写完就整体拒收并点名，重跑那几份
# 一个 Opus worker 当 Challenger：第 0 步 R bundle $C cx --role challenger --strict → verdicts_cx.jsonl
D merge $C --proposer codex cx             # 之后照上面协商到 open=0
D finish $C cx
R final $C cx
<PFX> -m ainiee_translate.batch apply $C $REV/apply_cx.json --source dual
```

`merge` 报 agreed/open 都是 0 说明没有要判的（全被闸门拦下，或 Codex 没报问题）。再读一轮用 `--group cx2`。写回后照例 `audit`。

## 审前 lint

模块的 `module.json` 可带 `"lint": [{"name", "re", "msg"}]`，`module load` 时并入本书 `work/decisions.json`（同名以书为准）；`audit` 与 `batch apply` 把命中报成警告 `rule:<name>`。审校开工前 `audit` 一遍，把 `rule:` 命中用脚本全书改掉（`batch apply --source editor`），别留给审校和协商去争。
