# PDF 翻译

PDF 解析成与 epub 同形的 `cache.json`：每段带 `extra.item_id`（节）、`tag_type`（`h1`–`h3` / `p`；PDF 书签是 `ncx_text`），所以 `scope`、按章分批、`verify`、`export --finalize` 都照常用。导出是**重排的 EPUB**（不保留原版式）+ 同名 `.md` / `.txt`。

## 选后端

| 后端 | 用于 | 依赖 |
|---|---|---|
| `pymupdf`（默认） | 有文字层的 PDF：电子书、calibre 导出、出版社 PDF | `pip install pymupdf` |
| `mineru` | 扫描件、公式、表格、多栏学术排版 | MinerU 自备（建议 GPU 机），本技能只导入结果 |

文字层太少（每页平均不足 100 字符）时 `pymupdf` 直接报错并提示改用 `mineru`，不会产出一堆空段。

```bash
<PFX> -m ainiee_translate.parse --input book.pdf --out "$WORK/work/cache.json"
# MinerU：在 GPU 机上 `mineru -p book.pdf -o mineru_out` 后把目录拷回，再导入
<PFX> -m ainiee_translate.parse --input book.pdf --pdf-backend mineru --mineru-dir mineru_out --out "$WORK/work/cache.json"
# 或让 parse 本机直接跑（命令可用 $AINIEE_MINERU_CMD 改，如 "conda run -n mineru mineru"）
<PFX> -m ainiee_translate.parse --input book.pdf --pdf-backend mineru --out "$WORK/work/cache.json"
```

## pymupdf 做了什么

- **页面杂项**：页码、页眉页脚（顶/底 10% 区域里在多页重复的行）、水印网址行删掉，解析时把删掉的行和次数打到 stderr——**看一眼**，误删正文就报 bug。
- **标题**：字号比正文大 15% 以上的行是标题，按字号排成 h1–h3；整行粗体的标题去掉 `<b>`。
- **段落**：首行缩进、行距明显变大、上一行短且以句末标点结束，三者之一就起新段；跨页时下一页首行不缩进就接上段。两端对齐被拆成多块的行先拼回一行。
- **连字符**：行末 `-` 只在拼起来的词在书里别处出现过时去掉（`transpor-`+`tation`），否则保留（`wheat-`+`colored`）。
- **斜体/粗体**：按字体名或标志位转成 `<i>`/`<b>`；calibre 这类 Type3 字体看不出样式时，本页的主正文字体（按全书字数排）算正体，其他正文字号的字体算斜体。
- **场景分隔**：`* * *` 一类的行和大段空白变成分隔标记（导出为 `<hr class="scene"/>` / `* * *`），不进翻译。
- **章节**：有 PDF 书签就按书签分节（书签标题作为 `ncx_text` 段，译后成为 EPUB 目录）；没有就按最大一级标题分节。
- **封面**：第一页只有一张图、没有文字时，导出时取作 EPUB 封面。

已知局限：书末名单/版权页这类无缩进的短行会并成一段（通常已被 `scope` 排除）；字体不跨页共享的孤立页（整页斜体的题记）可能斜体判反；正文里的插图不导出（只有封面）。

## MinerU 导入

读 `*_content_list.json`：`text`（`text_level` → 标题）、`list`、`page_footnote` 成段；`header` / `footer` / `page_number` / `aside_text` 丢弃；`image` / `table` / `equation` 不翻，挂在下一段前原样导出（图片拷进 EPUB，表格用 MinerU 的 HTML，公式保留 LaTeX 文本），其图注/表注成独立段要翻。

## 导出

```bash
<PFX> -m ainiee_translate.export --cache "$WORK/work/cache.json" --output "$WORK/out/" --input book.pdf [--finalize …] [--plain md,txt|none]
```

- `<名>_translated.epub`：每节一个 xhtml，译文优先、未译/排除段用原文；目录用译后的书签。
- `--finalize` 与 epub 项目相同（元数据、固定 identifier、逐段核对），之后 `.md`/`.txt` 从定稿 EPUB 生成，路径写进报告的 `plain`。
- 暂不出双语版。
