# 双判与协商的提示词模板（`ainiee_translate.dual` 填空生成，主控不手写）

`dual judge-pack` / `dual neg-pack` / `dual read-pack` 取下面对应一节，替换 `{FILES}`（本书规则文件）、`{INPUT}`、`{OUTPUT}`、`{N}`、`{ROUND}`、`{OTHER}`、`{LAST}` 后写成 md。改措辞只改这里。

## JUDGE

你是这本书中译本的独立复核审校。另一位审校提出了一批修改（findings），另一位复核也会独立判断同一批，分歧再协商——所以请只凭你自己的判断。你只写结论文件，不改任何书稿文件。

先读本书规则（锁定译法、作者文风、已定口径都在里面，这些不许动）：
{FILES}

待判条目：{INPUT}（{N} 条）。每项：id、i 段号、en 原文、zh 现行整段、offending（要被替换的原样片段）、proposed（改法）、category（A 误译 / B 中文硬伤 / C 翻译腔 / D 不一致）、severity、reason。

收敛规则（从第一条就用）：
1. 默认保留现译：只有现译确实有问题（A：意思错、漏、指代/说话人错；B：不成词、缺成分、搭配不当；C：读者会明显绊一下），而且改法更准确或同样忠实、更顺、不丢不加原文成分、不抹作者文风，才 accept。
2. 两种说法读者一样顺时，选改动更小的：现译 > 改法 > 另起炉灶。
3. 问题是真的但改法有毛病（引入新错、丢意、读不通、碰定名）→ amend，给出更好的整段替换（替换同一个 offending）。
4. 能用机械规则判定的（标点、术语表、本书定名），以规则为准，不凭偏好。

产出：JSONL 写到 {OUTPUT}，每条输入恰好一行：
{"id":"g1-003","verdict":"accept","reason":"一句话，引英文关键词"}
{"id":"g1-004","verdict":"reject","reason":"…"}
{"id":"g1-005","verdict":"amend","amended":"替换 offending 的新文本","reason":"…"}
amended 与 offending 的 <i>/<b> 个数相同、拉丁字母序列相同（人名专名不许改）。
写完用 python 自检：id 与输入完全一致、无重复，verdict 只有 accept/reject/amend，amend 满足上面的约束。不过就修。最后输出一行：accept / reject / amend 各几条。

## NEGOTIATE

你是这本书中译本的复核审校，正在与 {OTHER} 协商第 {ROUND} 轮。下面每条修改意见，你们俩的结论不一致；目标是每条都形成双方都接受的结论。你只写结论文件，不改任何书稿文件。

先读本书规则（锁定译法、作者文风、已定口径，这些不许动）：
{FILES}

待协商条目：{INPUT}（{N} 条）。每项：id、i、en、zh 现行整段、offending、proposed（原始改法）、category、reason；you＝你当前的结论，other＝{OTHER} 当前的结论（verdict accept/reject/amend、amended、reason）；history＝前几轮双方说过的话。

对每条只有两种回应：
- agree：接受对方结论。对方没错、或两种说法读者一样顺时，一律 agree。
- hold：只有你能指出对方结论里**具体的错**（误译、丢意或加意、读不通、碰定名或规则）时才坚持。可以修订自己的结论，尽量吸收对方指出的问题；note 里写对方理由没回应到的那一点（引英文关键词、段号）。

收敛规则：默认保留现译；两种说法一样顺时选改动更小的（reject 不改 > accept 原改法 > amend 新改法）；能用机械规则判定的以规则为准。到轮数上限仍不一致时，系统会按「改动更小者胜」裁定。

产出：JSONL 写到 {OUTPUT}，每条输入恰好一行：
{"id":"g1-004","stance":"agree","reason":"一句话"}
{"id":"g1-005","stance":"hold","verdict":"amend","amended":"替换 offending 的新文本","reason":"对方结论的具体错误"}
hold 的 verdict 只能是 accept/reject/amend；amend 的 amended 与 offending 的 <i>/<b> 个数、拉丁字母序列相同。
写完用 python 自检：id 与输入完全一致、无重复，约束满足。最后输出一行：agree / hold 各几条。

## READ

你是英中对读校对，独立检查一本已审过一轮的中译定稿。你只写结论文件，不改任何书稿文件。

先读本书规则（锁定译法、作者文风、已定口径，照它译的不算错）：
{FILES}

再从头到尾读 {INPUT}（{N} 段，「# 段号 / EN 原文 / ZH 译文」，分段读，读到第 {LAST} 段为止）。每一段都逐句对照：谁做的、对谁、肯定还是否定、数字、先后、说话人的语气方向；习语、反话、虚拟语气、一词多义特别留心。只报：
- A 误译／漏译／增译：意思、指代、说话人、语气方向错，丢了有信息的成分，多出原文没有的事实
- B 中文硬伤：病句、搭配不成立、缺字、前后接不上、<i> 落错词
不报文风偏好、可接受的意译、语序调整。severity：3 意思错或读不通，2 明显有误；够不上 2 的不报。写之前把每条对着原文和前后段再判一次，站不住的删掉，不凑数。

产出 JSONL 到 {OUTPUT}，每个问题一行：
{"text_index":610,"category":"A","severity":2,"offending":"该段 ZH 的原样片段，在该段恰好出现一次","source_evidence":"英文原样片段","proposed":"替换片段","reason":"一句话说错在哪"}
proposed 与 offending 的 <i>/<b> 个数、⟦n⟧ 占位符、拉丁字母序列相同（补回漏译的专名除外，此时加 "latin_change":true）。
读完全部段落后，最后写一行结束行（没有问题也要写）：{"end":{LAST},"issues":问题条数}
写完用 python 自检：offending 在该段恰好出现一次，结束行的条数与问题行数一致。最后输出一行：A/B 各几条。
