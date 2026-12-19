// Workflow 模板：协商轮里 Opus 一侧的回应——每个 dual/neg_opus_r<N>_G.md 派一个 worker。
// 用法：主控先跑 `dual neg-pack <cache> --side opus G…`，把打印出的 md 路径原样传入：
//   Workflow({ scriptPath: <本文件的副本>, args: { prompts: ["/abs/.../neg_opus_r2_g1.md", …] } })
// worker 只读 md 里列的文件、只写 md 指定的 .jsonl；之后主控跑 `dual neg-collect --side opus`。
// 第一轮的 Opus 一侧就是 Challenger（verdicts_G.jsonl），不需要本模板。
export const meta = {
  name: 'dual-negotiate-opus',
  description: 'Opus answers one negotiation round per group file (agree / hold)',
  phases: [{ title: 'Negotiate' }],
}
const { prompts } = args
// q()：拼进 shell 命令的路径一律经它加单引号（工程目录常带空格）。本模板只把路径交给 Read，不拼命令；
// 留着供以后加命令时用，tests/test_workflow_templates.py 会拦裸路径。
const q = s => `'${String(s).replace(/'/g, `'\\''`)}'`
const W = 'ainiee-translate:worker'
phase('Negotiate')
await agent('只回复 ok。', { label: 'warm-cache', phase: 'Negotiate', agentType: W, model: 'opus', effort: 'low' })
const res = await parallel(prompts.map(p => () => agent(
  `读 ${p} 并严格照做。`,
  { label: `opus:${p.split('/').pop().replace('.md', '')}`, phase: 'Negotiate', agentType: W, model: 'opus' })))
return prompts.map((p, i) => ({ prompt: p, done: res[i] !== null }))
