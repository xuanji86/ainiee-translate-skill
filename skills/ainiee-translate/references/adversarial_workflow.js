// Workflow 脚本模板：对抗审主流程，每组 盲读+对读 → Reviewer → 闸门 → Challenger，全部 Reviewer 落地后一个 Consistency auditor。
// 为什么用它：主控逐个派 agent 时，每个 agent 回报都会唤醒主控、把整段主会话上下文重读一遍（NF6 实测 91 次回报约 $13，且审到一半触发上下文压缩）。
// 用 Workflow 编排，主控只收一次结果。
// 用法：主控先跑（命令见 adversarial_review.md §0–0.6）
//   batch split --stage review --prefix g …；review rules g1 …；review blind g1 …；review coverage g1 … --todo
//   并把 review_prompts.md 里五个角色的 prompt 填好占位（{N} 保留），写成 <REV>/prompts/{blind,pair,reviewer,challenger,consistency}.md
//   consistency.md 里读的 inventory.json 由本脚本在 Consistency 前生成（--range 用 args.range）。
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
const W = 'ainiee-translate:worker'   // 只开 Read/Write/Bash 的插件子代理：首轮提示约 8k，general-purpose 约 72k
const M = model || 'opus'
const RUN = { type: 'object', properties: { ok: { type: 'boolean' }, tail: { type: 'string' } }, required: ['ok'] }

const role = (r, g, extra) => agent(
  `读 ${rev}/prompts/${r}.md 并严格照做。你负责的组 {N} = ${g}。${extra || ''}`,
  { label: `${r}:${g}`, phase: r === 'blind' || r === 'pair' ? 'Read' : r === 'challenger' ? 'Challenge' : 'Review', agentType: W, model: M })

// 机械步骤交给最便宜的 worker：只跑命令、回报退出码和最后几行，不改文件。
const sh = (label, phase, cmds) => agent(
  `依次运行下面的命令，不改任何文件。全部退出码为 0 时 ok=true；tail 放最后一条失败命令（或最后一条命令）输出的末 15 行。\n` +
  cmds.map(c => `${pfx} -m ainiee_translate.${c}`).join('\n'),
  { label, phase, schema: RUN, agentType: W, model: 'haiku', effort: 'low' })

// 先让一个同模型的 worker 把共用前缀写进 prompt 缓存，后面整波并发的 agent 才能命中；同时发出的话一个也命中不了。
await agent('只回复 ok。', { label: 'warm-cache', phase: 'Read', agentType: W, model: M, effort: 'low' })

phase('Read')
const results = await pipeline(
  groups,
  // 盲读与对读互不依赖，同组并行
  g => parallel([() => role('blind', g), () => role('pair', g)]),
  async (_, g) => {
    const r = await sh(`hints+coverage:${g}`, 'Read',
      [`review hints ${cache} ${q(`${rev}/flags_${g}.jsonl`)}`, `review coverage ${cache} ${g}`])
    if (!r || !r.ok) log(`${g}: hints/coverage 未过（${r ? r.tail.slice(-200) : '无结果'}），Reviewer 照常跑，主控事后补对读`)
    return r
  },
  (_, g) => role('reviewer', g),
  async (_, g) => {
    const r = await sh(`gate:${g}`, 'Review',
      [`review pre ${cache} ${q(`${rev}/findings_${g}.jsonl`)}`, `review segs --mode slim ${cache} ${q(`${rev}/findings_${g}.pre.jsonl`)}`])
    if (!r || !r.ok) throw new Error(`${g}: gate failed ${r ? r.tail.slice(-300) : ''}`)
    return r
  },
  (_, g) => role('challenger', g),
  (out, g) => ({ group: g, done: out !== null }),
)

phase('Consistency')
const inv = await sh('inventory', 'Consistency', [`review inventory ${cache} --range ${range}`])
const consistency = inv && inv.ok ? await role('consistency', 'D') : null
if (!consistency) log('Consistency auditor 没跑成，主控单独补')

const done = results.filter(r => r && r.done).map(r => r.group)
const failed = groups.filter(g => !done.includes(g))
if (failed.length) log(`未走完的组：${failed.join(', ')}，主控逐组补跑`)
return { done, failed, consistency: !!consistency }
