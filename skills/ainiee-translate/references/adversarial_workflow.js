// Workflow 脚本模板：对抗审主流程，每组 盲读+对读 → Reviewer → 闸门 → Challenger，全部 Reviewer 落地后一个 Consistency auditor。
// 为什么用它：主控逐个派 agent 时，每个 agent 回报都会唤醒主控、把整段主会话上下文重读一遍（NF6 实测 91 次回报约 $13，且审到一半触发上下文压缩）。
// 用 Workflow 编排，主控只收一次结果。
// 用法：主控先跑（命令见 adversarial_review.md §0–0.6）
//   batch split --stage review --prefix g …；review rules g1 …；review blind g1 …；review coverage g1 … --todo
//   并把 review_prompts.md 里五个角色的 prompt 填好占位（{N} 保留），写成 <REV>/prompts/{blind,pair,reviewer,challenger,consistency}.md
//   没有单独的机械步骤 agent：hints/coverage、pre/segs 由 Reviewer/Challenger 第 0 步的 `review bundle` 完成，
//   inventory 由 Consistency auditor 第 0 步运行（--range 用 args.range）。
// 然后 Workflow({ scriptPath: <本文件的副本>, args: { proj: "/abs/proj", pfx: "PYTHONPATH=… python", rev: "/abs/proj/work/review",
//                 groups: ["g1","g2",…], range: "1-2081", model: "opus" } })
// 返回各组状态；review log / stats / final / batch apply / merge / pick 仍由主控执行（只有主控写 cache.json）。
export const meta = {
  name: 'ainiee-adversarial-review',
  description: 'Per group: blind + pair read, reviewer, gate, challenger; then one consistency auditor',
  phases: [{ title: 'Read' }, { title: 'Review' }, { title: 'Challenge' }, { title: 'Consistency' }],
}

const { proj, pfx, rev, groups, range, model } = args
// q()：拼进 shell 命令的路径一律经它加单引号（工程目录常带空格，如 ~/Desktop/Star Trek）。tests/test_workflow_templates.py 会拦裸路径。
const q = s => `'${String(s).replace(/'/g, `'\\''`)}'`
const cache = q(`${proj}/work/cache.json`)
const W = 'ainiee-translate:worker'   // 只开 Read/Write/Edit/Bash 的插件子代理：首轮提示约 8k，general-purpose 约 72k
const M = model || 'opus'

const role = (r, g, extra) => agent(
  `读 ${rev}/prompts/${r}.md 并严格照做。你负责的组 {N} = ${g}。${extra || ''}`,
  { label: `${r}:${g}`, phase: r === 'blind' || r === 'pair' ? 'Read' : 'Consistency', agentType: W, model: M })

// Reviewer / Challenger：第 0 步跑 `review bundle`——它先做原来交给 Haiku 的机械步骤（reviewer：hints + coverage；
// challenger：pre + segs --mode slim，只写本组自己的文件），再把角色 prompt、分类清单、规则、红线、输入拼成 1–3 个文件。
// agent 一轮并行读完、一次 Write、跑 check 到 OK。ENT 实测旧流程 Reviewer 平均 14.8 轮、Challenger 12 轮（逐个文件 Bash python 读）。
const bundled = (r, g) => agent(
  `第 0 步运行下面这条命令。它打印 BUNDLE 及 1–3 个文件路径：在同一条消息里并行 Read 这些文件，之后不再读别的文件，` +
  `照其中「任务」与「交付」执行（产出用一次 Write 写出，再跑交付里的检查命令到 OK）。` +
  (r === 'challenger' ? `若打印的是 NOTHING_TO_CHALLENGE，什么都不做，直接回报「无需 Challenger」。` : '') +
  `\n${pfx} -m ainiee_translate.review bundle ${cache} ${g} --role ${r} --dir ${q(rev)}`,
  { label: `${r}:${g}`, phase: r === 'reviewer' ? 'Review' : 'Challenge', agentType: W, model: M })

// 先让一个同模型的 worker 把共用前缀写进 prompt 缓存，后面整波并发的 agent 才能命中；同时发出的话一个也命中不了。
await agent('只回复 ok。', { label: 'warm-cache', phase: 'Read', agentType: W, model: M, effort: 'low' })

phase('Read')
const results = await pipeline(
  groups,
  // 盲读与对读互不依赖，同组并行
  g => parallel([() => role('blind', g), () => role('pair', g)]),
  (_, g) => bundled('reviewer', g),
  (_, g) => bundled('challenger', g),
  (out, g) => ({ group: g, done: out !== null }),
)

phase('Consistency')
const consistency = await role('consistency', 'D',
  `开始前先运行这条命令生成 inventory.json：\n${pfx} -m ainiee_translate.review inventory ${cache} --range ${range} --dir ${q(rev)}`)
if (!consistency) log('Consistency auditor 没跑成，主控单独补')

const done = results.filter(r => r && r.done).map(r => r.group)
const failed = groups.filter(g => !done.includes(g))
if (failed.length) log(`未走完的组：${failed.join(', ')}，主控逐组补跑`)
return { done, failed, consistency: !!consistency }
