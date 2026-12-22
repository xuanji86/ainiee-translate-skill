import itertools
import re
from pathlib import Path

from bs4 import BeautifulSoup, Tag, NavigableString


from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheFile import CacheFile
from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheItem import CacheItem
from ainiee_translate._vendor.ModuleFolders.Service.Cache.CacheProject import ProjectType
from ainiee_translate._vendor.ModuleFolders.Domain.FileAccessor.EpubAccessor import EpubAccessor
from ainiee_translate._vendor.ModuleFolders.Domain.FileReader.BaseReader import (
    BaseSourceReader,
    InputConfig,
    PreReadMetadata
)


# 内联强调标记：源文里的斜体/粗体在 source_text 中以 <i>…</i> / <b>…</b> 形式
# 保留，译者需原样保留标记；EpubWriter 回写时按该段 original_html 的实际写法
# （<i>、<em>、<span class="italic"> …）还原。
INLINE_MARKS = {
    "i": ("i", "em", "cite", "dfn", "var"),
    "b": ("b", "strong"),
}
INLINE_CLASS_MARKS = {"italic": "i", "italics": "i", "bold": "b"}
_TAG_TO_MARK = {t: m for m, tags in INLINE_MARKS.items() for t in tags}
# 出版社 CSS 常给类名加编号（italic1、bold2），去掉尾部数字再查
_CLASS_NUM_SUFFIX = re.compile(r"\d+$")


def class_mark(cls: str) -> str | None:
    """CSS 类名对应的内联标记字母（i/b）。"""
    return INLINE_CLASS_MARKS.get(_CLASS_NUM_SUFFIX.sub("", cls))


def mark_for(tag: Tag) -> str | None:
    """该元素对应的内联标记字母（i/b），不是强调元素则返回 None。"""
    if tag.name in _TAG_TO_MARK:
        return _TAG_TO_MARK[tag.name]
    for cls in tag.get("class") or ():
        if mark := class_mark(cls):
            return mark
    return None


# 链接 / 锚点 / 换行占位符：段内的脚注引用、<a href>、带 id 的锚点、行内图片、<br/>（诗行）在
# source_text 里写成 ⟦n⟧（整个元素，不译）或 ⟦n⟧…⟦/n⟧（元素包住的文字照译），
# 原 HTML 存在 extra["epub_tokens"]，导出时只有这些存档片段会还原成标签。
TOKEN_RE = re.compile(r"⟦/?\d+⟧")
_ONLY_TOKENS = re.compile(r"(?:\s*⟦\d+⟧)+\s*")
_NOTE_LABEL = re.compile(r"[\[(]?(?:\d{1,3}|[a-z]|[*†‡§¶#※⁎⁑⁂]{1,3}|[¹²³⁴⁵⁶⁷⁸⁹⁰]{1,3})[\])]?\.?")
_ATOMIC_TAGS = ("img", "image", "svg", "br")


def _has_link_or_anchor(tag: Tag) -> bool:
    return bool(tag.has_attr("id") or tag.has_attr("xml:id")
                or (tag.name == "a" and (tag.has_attr("href") or tag.has_attr("name"))))


def _is_note_reference(tag: Tag) -> bool:
    """脚注/尾注引用：指向书内某处的链接，且文字只是序号或符号（1、[2]、*、†）。"""
    if tag.name != "a" or "#" not in str(tag.get("href", "")):
        return False
    semantics = " ".join([str(tag.get("epub:type", "")), str(tag.get("role", ""))]
                         + list(tag.get("class") or ())).lower()
    if any(w in semantics for w in ("noteref", "footnote", "endnote")):
        return True
    return _NOTE_LABEL.fullmatch(tag.get_text().strip()) is not None


def _attr_escape(s) -> str:
    return str(s).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _open_tag(tag: Tag) -> str:
    attrs = "".join(' {}="{}"'.format(k, _attr_escape(" ".join(v) if isinstance(v, list) else v))
                    for k, v in tag.attrs.items())
    return f"<{tag.name}{attrs}>"


def extract_text_with_marks(html: str) -> str:
    """把标签内容抽成纯文本，但保留内联强调为 <i>/<b> 标记（不出链接占位符）。

    同时修掉 soup.get_text(strip=True) 的老问题：它对每个文本片段单独 strip
    再无缝拼接，会把 "her <i>blade</i> fell" 挤成 "herbladefell"。这里保留
    片段间空白，最后统一折叠。
    """
    return _extract(html, None)


def extract_text_and_tokens(html: str) -> tuple[str, dict]:
    """同 extract_text_with_marks，另把段内链接/锚点/图片换成 ⟦n⟧ 占位符。
    返回 (文本, {"1": 整元素 HTML, "2": 开标签, "/2": 闭标签, …})，编号按出现顺序从 1 起。"""
    tokens: dict = {}
    text = _extract(html, tokens)
    if not tokens:
        return text, {}
    order: dict = {}
    for m in TOKEN_RE.finditer(text):
        order.setdefault(m.group().strip("⟦⟧/"), str(len(order) + 1))

    def renum(m):
        old = m.group().strip("⟦⟧/")
        return m.group().replace(old, order[old])
    out = {}
    for k, v in tokens.items():
        old = k.lstrip("/")
        if old in order:
            out[k.replace(old, order[old])] = v
    return TOKEN_RE.sub(renum, text), out


def _extract(html: str, tokens) -> str:
    counter = [0]

    def atom(node: Tag) -> str:
        counter[0] += 1
        tokens[str(counter[0])] = str(node)
        return f"⟦{counter[0]}⟧"

    def walk(node, depth: int) -> str:
        if isinstance(node, NavigableString):
            return str(node)
        if not isinstance(node, Tag):
            return ""
        # 段落根元素自身的属性由 EpubWriter 复刻，只给后代出占位符
        tokenize = tokens is not None and depth > 0
        if tokenize and (node.name in _ATOMIC_TAGS or _is_note_reference(node)
                         or (_has_link_or_anchor(node) and not node.get_text().strip())):
            return atom(node)
        if tokenize and _has_link_or_anchor(node):
            counter[0] += 1
            n = str(counter[0])
            tokens[n], tokens["/" + n] = _open_tag(node), f"</{node.name}>"
            inner = "".join(walk(c, depth + 1) for c in node.children)
            return f"⟦{n}⟧{inner}⟦/{n}⟧"
        if node.name == "br":       # 不出占位符时（ncx、repair）至少留个空格，别把两行粘成一个词
            return " "
        inner = "".join(walk(c, depth + 1) for c in node.children)
        mark = mark_for(node)
        if tokenize and mark is None and _ONLY_TOKENS.fullmatch(inner):
            # <sup><a href="#n1">1</a></sup>：外层只包着占位符，整个元素收成一个
            for t in TOKEN_RE.findall(inner):
                tokens.pop(t.strip("⟦⟧"), None)
            return atom(node)
        if mark and inner.strip():
            # 同类标记嵌套（<span class="italic"><span><i>x</i></span></span>）不重复包裹
            if inner.startswith(f"<{mark}>") and inner.endswith(f"</{mark}>"):
                return inner
            return f"<{mark}>{inner}</{mark}>"
        return inner

    soup = BeautifulSoup(html, "html.parser")
    text = "".join(walk(c, 0) for c in soup.contents)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t\r\n\u3000]+", " ", text).strip()
    # 标记贴边的空白挪到标记外，保证 "<i>x</i>" 内部不带首尾空格
    text = re.sub(r"<([ib])>[ ]+", r" <\1>", text)
    text = re.sub(r"[ ]+</([ib])>", r"</\1> ", text)
    return re.sub(r"[ ]{2,}", " ", text).strip()


class EpubReader(BaseSourceReader):
    def __init__(self, input_config: InputConfig):
        super().__init__(input_config)
        self.file_accessor = EpubAccessor()

    @classmethod
    def get_project_type(cls):
        return ProjectType.EPUB

    @property
    def support_file(self):
        return 'epub'

    # 正则字典，只包含成对标签，暂不考虑自闭合标签
    TAG_PATTERNS_LIST = [
        ("heading", r"<h[1-7]\b[^>]*>(.*?)</h[1-7]>", []),
        ("li", r"<li\b[^>]*>(.*?)</li>", ['p']), # 有些p标签内容嵌套在li标签里
        ("p", r"<p\b[^>]*>(.*?)</p>", []),

        ("blockquote", r"<blockquote\b[^>]*>(.*?)</blockquote>", []),
        ("text", r"<text\b[^>]*>(.*?)</text>", []),
        ("td", r"<td\b[^>]*>(.*?)</td>", []),

        # div标签要放在最后面，这是提取不到前面任何文本内容再考虑的标签
        ("div", r"<div\b[^>]*>(.*?)</div>", ['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'h7', 'li', 'text', 'blockquote', 'td']),
    ]

    def on_read_source(self, file_path: Path, pre_read_metadata: PreReadMetadata) -> CacheFile:
        items = []
        for item_id, filename, content in self.file_accessor.read_content(file_path):
            # 判断是否是 NCX 文件（目录文件）
            if filename.endswith('.ncx'):
                ncx_items = self._read_ncx_content(item_id, content)
                items.extend(ncx_items)
            else:
                # XHTML 处理逻辑
                xhtml_items = self._read_xhtml_content(item_id, content)
                items.extend(xhtml_items)
        return CacheFile(items=items)

    def _read_xhtml_content(self, item_id, html_content):
        """从 XHTML 文件中提取文本内容"""
        items = []
        for tag_type, pattern, forbidden_tags in self.TAG_PATTERNS_LIST:
            # 使用 finditer 查找所有匹配项，可以迭代处理
            for match in re.finditer(pattern, html_content, re.DOTALL):
                html_text_A = match.group(0)  # 完整匹配到的HTML标签

                # 针对同名嵌套标签内容的处理。正则提取时标签提前闭合，而造成的提取错误。只提取同名子标签的内容，放弃父级标签的内容
                html_text_B = self.extract_inner_html_from_incomplete_tag(html_text_A)

                # 处理多层嵌套标签的情况，找到存储文本内容的标签
                tag_type_refined, html_text_C = self.extract_epub_content_refined(html_text_B)
                if not html_text_C: 
                    continue

                # 提取纯文本，并处理嵌套标签
                soup = BeautifulSoup(html_text_C, 'html.parser')
                text_content, tokens = extract_text_and_tokens(html_text_C)

                if not TOKEN_RE.sub("", text_content).strip():  # 空文本，或只有图片/锚点
                    continue

                if forbidden_tags:
                    # 检查是否包含禁止的子标签
                    forbidden_soup_elemnt = soup.find(forbidden_tags)
                    if forbidden_soup_elemnt is not None:
                        continue
                    
                extra = {
                    "original_html": html_text_C,
                    "tag_type": tag_type_refined,
                    "item_id": item_id,
                }
                if tokens:
                    extra["epub_tokens"] = tokens
                items.append(CacheItem(source_text=text_content, extra=extra))
        return items

    def _read_ncx_content(self, item_id, ncx_content):
        """从 NCX 文件（toc.ncx）中提取 text 标签的文本
        
        NCX 文件结构示例:
        <navPoint id="navpoint1" playOrder="1">
            <navLabel><text>Chapter 1</text></navLabel>
            <content src="chapter1.xhtml"/>
        </navPoint>
        """
        items = []
        
        # 匹配 <text>...</text> 标签（NCX 文件中的目录文本）
        # 使用非贪婪匹配确保正确提取嵌套结构中的内容
        text_pattern = r'<text\b[^>]*>(.*?)</text>'
        
        for match in re.finditer(text_pattern, ncx_content, re.DOTALL):
            original_html = match.group(0)  # 完整的 <text>...</text>
            # 走同一套抽取：解 HTML 实体（&#x2019; → ’）、保留行内强调、修好空格。
            # 旧版这里用裸 match.group(1).strip()，实体会原样漏进 source_text。
            text_content = extract_text_with_marks(match.group(1))

            if not text_content:
                continue
                
            extra = {
                "original_html": original_html,
                "tag_type": "ncx_text",
                "item_id": item_id,
            }
            items.append(CacheItem(source_text=text_content, extra=extra))
        
        return items

    def _extract_balanced_tag(self, html_string: str, tag_name: str, start_pos: int = 0, nth: int = 0):
        """从 html_string 中提取完整的平衡标签，正确处理同名嵌套。nth：取第几个（从 0 起）同名开标签。

        与非贪婪正则不同，此方法通过跟踪嵌套深度来找到正确的闭合标签。
        例如对于 <span><span>text</span></span>，能正确匹配完整的外层标签，
        而非在第一个 </span> 处截断。
        """
        open_pattern = re.compile(
            r'<{0}(?![a-zA-Z0-9\-_])[^>]*>'.format(re.escape(tag_name)),
            re.IGNORECASE
        )
        close_pattern = re.compile(
            r'</{0}>'.format(re.escape(tag_name)),
            re.IGNORECASE
        )

        open_match = next(itertools.islice(open_pattern.finditer(html_string, start_pos), nth, None), None)
        if not open_match:
            return None

        tag_start = open_match.start()
        depth = 1
        search_pos = open_match.end()

        while depth > 0 and search_pos < len(html_string):
            next_open = open_pattern.search(html_string, search_pos)
            next_close = close_pattern.search(html_string, search_pos)

            if next_close is None:
                return None  # 没有闭合标签，不平衡

            if next_open is not None and next_open.start() < next_close.start():
                depth += 1
                search_pos = next_open.end()
            else:
                depth -= 1
                search_pos = next_close.end()
                if depth == 0:
                    return html_string[tag_start:search_pos]

        return None

    # 提取最内层包含文本的标签及其内容（改进点：可以考虑保留部分标签的内容，比如span）
    def extract_epub_content_refined(self, html_string: str):
        """
        从HTML字符串中提取最内层包含实际内容的标签及其原始字符串
        
        参数:
            html_string: 待解析的HTML片段字符串
            
        返回:
            元组(标签名, 标签原始完整字符串) 或 (None, None)
            保持原始字符串中的属性顺序和格式
        """
        if not html_string or not html_string.strip():
            return None, None

        # 首先用BeautifulSoup分析结构
        soup = BeautifulSoup(html_string.strip(), 'html.parser')
        
        # 查找第一个实际标签
        top_tag = None
        for element in soup.contents:
            if isinstance(element, Tag):
                top_tag = element
                break

        if not top_tag:
            return None, None

        # 迭代查找最具体的标签
        current_tag = top_tag
        while True:
            text_containing_children = []
            for child in current_tag.children:
                has_meaningful_text = False
                if isinstance(child, NavigableString):
                    if child.strip():
                        has_meaningful_text = True
                elif isinstance(child, Tag):
                    if child.get_text(strip=True):
                        has_meaningful_text = True

                if has_meaningful_text:
                    text_containing_children.append(child)

            num_text_children = len(text_containing_children)

            if num_text_children == 1:
                the_child = text_containing_children[0]
                if isinstance(the_child, Tag):
                    current_tag = the_child
                    continue
                else:
                    break
            else:
                break

        # 获取标签在原始字符串中的位置
        original_html = html_string.strip()
        tag_name = current_tag.name

        # 如果最内层标签就是最外层标签（没有向下钻取），直接返回原始 HTML
        if current_tag == top_tag:
            return tag_name, original_html

        # 否则，使用平衡标签提取找到正确的内层标签（正确处理同名嵌套）
        # 取"包住 current_tag 的第一个同名标签"，不是文档里第一个同名标签：
        # <p><a id="e1"></a><a href>T</a></p> 里第一个 <a> 是前面的空锚点，取它整段会被当成空文本丢掉
        nth = next(i for i, t in enumerate(soup.find_all(tag_name))
                   if t is current_tag or any(p is t for p in current_tag.parents))
        balanced_tag = self._extract_balanced_tag(original_html, tag_name, nth=nth)
        if balanced_tag:
            return tag_name, balanced_tag
        else:
            # 如果平衡提取失败，回退到BeautifulSoup生成
            return current_tag.name, str(current_tag)
        
    # 提取同名嵌套标签的完整子标签内容
    def extract_inner_html_from_incomplete_tag(self, html_string: str) -> str:
        """
        识别残缺的非闭合标签内容，并自动提取第一个符合条件的同名子标签的原始内容。
        如果不是残缺标签，或者没有找到合适的子标签，则返回原内容。
        提取子标签时，使用正则表达式以获取原始字符串内容。

        Args:
            html_string: HTML内容字符串

        Returns:
            处理后的HTML内容 (可能是原始子标签的字符串，或原输入内容)
        """
        # 确定第一个标签的名称
        first_tag_name_match = re.match(rf'<([a-zA-Z][a-zA-Z0-9]*)(?![a-zA-Z0-9\-_])', html_string)
        if not first_tag_name_match:
            # 如果字符串不是以一个可识别的标签开头，则返回原内容
            return html_string

        tag_name = first_tag_name_match.group(1)

        # 构建用于查找开标签和闭标签的正则表达式 (忽略大小写)
        open_tag_pattern = rf'<{tag_name}(?![a-zA-Z0-9\-_])[^>]*>'
        close_tag_pattern = rf'</{tag_name}>'

        # 统计开标签和闭标签的数量
        open_tags_found = re.findall(open_tag_pattern, html_string, re.IGNORECASE)
        close_tags_found = re.findall(close_tag_pattern, html_string, re.IGNORECASE)

        # 如果开标签数量大于闭标签数量，则认为可能是残缺标签
        if len(open_tags_found) > len(close_tags_found):
            # 找到第一个主开标签的结束位置，以便从其后开始搜索子标签
            first_actual_open_tag_match = re.search(open_tag_pattern, html_string, re.IGNORECASE)
            
            if not first_actual_open_tag_match:
                return html_string 
                
            # 从第一个主开标签之后的内容中搜索子标签
            search_start_offset = first_actual_open_tag_match.end()

            # 使用平衡标签提取找到第一个完整的同名子标签（正确处理多层嵌套）
            balanced_inner = self._extract_balanced_tag(html_string, tag_name, search_start_offset)
            if balanced_inner:
                return balanced_inner
        
        # 如果标签不是残缺的，或者没有找到符合条件的子标签，则返回原内容
        return html_string