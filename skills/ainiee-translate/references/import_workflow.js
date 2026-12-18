// Workflow 脚本模板：导入用户自译稿——每组一个 Sonnet worker 把用户原文搬进对应英文段、补 <i>/<b>，自己跑 check 到 OK。
// 为什么用 Workflow：ENT《人之善行》主控逐个派 28 组，回报把主会话唤醒了上百次；Workflow 下主控只收一次结果。
// 用法：主控先跑
//   <PFX> -m ainiee_translate.user_import align <PROJ>/work/cache.json <用户译稿.txt> --out-dir <PROJ>/work/import
// 然后 Workflow({ scriptPath: <本文件的副本>, args: { groups: <<dir>/groups.json 的内容原样传入>, model: "sonnet" } })
// groups.json 每项 {group, files}：files 是该组的 1–2 个 md（超过 Read 单次上限就切开）。agent 只读这些文件、只写 groups/out_gN.jsonl，不碰 cache.json。
// 返回各组 ok / missing / unsure；merge（重新 check 每组）、batch write、补译 missing 仍由主控执行。
export const meta = {
  name: 'ainiee-import-translation',
  description: "Move the user's own translation onto source segments, one worker per group, checked by user_import check",
  phases: [{ title: 'Import' }, { title: 'Retry' }],
}

const { groups, model } = args
const files = Object.fromEntries(groups.map(x => [x.group, x.files]))
const ids = groups.map(x => x.group)
// q()：拼进 shell 命令的路径一律经它加单引号（工程目录常带空格）。本模板不拼命令（检查命令由 align 写进 gN.md，已 shlex 转义），
// 交给 Read 工具的路径不能加引号；留着 q() 供以后加命令时用，tests/test_workflow_templates.py 会拦裸路径。
const q = s => `'${String(s).replace(/'/g, `'\\''`)}'`
const W = 'ainiee-translate:worker'   // 只开 Read/Write/Edit/Bash 的插件子代理
const M = model || 'sonnet'           // 只搬运不翻译：ENT 28 组用 Sonnet 全部过 check
const OUT = {
  type: 'object',
  properties: { group: { type: 'string' }, ok: { type: 'boolean' },
                missing: { type: 'array', items: { type: 'number' } }, unsure: { type: 'array', items: { type: 'string' } } },
  required: ['group', 'ok'],
}

// 共用部分放最前、逐字相同：并行 agent 更容易命中 prompt 缓存。gN.md 里有任务、检查命令和全部输入。
const importPrompt = (g, note) =>
  `在同一条消息里并行 Read 下面这些文件（只读这些），照其中的任务执行，检查命令输出 OK 为止：${files[g].join(' ')}` +
  `${note ? '\n' + note : ''}\n返回 StructuredOutput：group="${g}"、ok（最后一次检查输出 OK）、missing（text_index 列表）、unsure（≤10 条「段号：一句话」）。`

phase('Import')
await agent('只回复 ok。', { label: 'warm-cache', phase: 'Import', model: M, agentType: W, effort: 'low' })
const results = await pipeline(
  ids,
  g => agent(importPrompt(g), { label: `import:${g}`, phase: 'Import', schema: OUT, model: M, agentType: W }),
  async (r, g) => {
    if (r && r.ok) return r
    log(`${g}: check not OK — re-dispatching once`)
    return agent(importPrompt(g, `上一轮没跑到 OK。先读已写的 out_${g}.jsonl（与上面文件同目录），跑检查命令看报错，用 Edit 只修报错的段。`),
      { label: `retry:${g}`, phase: 'Retry', schema: OUT, model: M, agentType: W })
  },
)

const ok = results.filter(r => r && r.ok).map(r => r.group)
const failed = ids.filter(g => !ok.includes(g))
if (failed.length) log(`still failing: ${failed.join(', ')} — main agent fixes or merges with --force (they go to missing)`)
return {
  ok, failed,
  missing: Object.fromEntries(results.filter(Boolean).map(r => [r.group, r.missing || []])),
  unsure: Object.fromEntries(results.filter(Boolean).map(r => [r.group, r.unsure || []])),
}
