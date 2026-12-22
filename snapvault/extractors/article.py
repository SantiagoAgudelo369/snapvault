import re
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from html.parser import HTMLParser
from itertools import chain
from urllib.parse import urljoin

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import (
    CodeBlock,
    Emphasis,
    Heading,
    Image,
    LineBreak,
    Link,
    ListBlock,
    Paragraph,
    Quote,
    Strong,
    Text,
)

PRIORITY = 100
HIDDEN = {"script", "style", "nav", "footer", "header", "aside", "noscript", "head",
          "iframe", "object", "template", "form", "svg", "title"}
CONTROLS = {"select", "textarea", "datalist"}
NOISE = {"navbox", "infobox", "ambox", "metadata", "mw-editsection", "reference",
         "reflist", "hatnote", "noprint", "sidebar", "toc"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr"}
CONTAINERS = {
    "div", "section", "article", "main", "body", "html", "li", "table", "thead",
    "tbody", "tfoot", "tr", "td", "th", "figure", "figcaption", "details", "summary",
    "dl", "dt", "dd",
}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCK_TAGS = CONTAINERS | HEADINGS | {"p", "pre", "blockquote", "ul", "ol"}
PARAGRAPH_BOUNDARIES = CONTAINERS | HIDDEN | {"ul", "ol"}
LIST_BOUNDARIES = {"ul", "ol"} | HIDDEN
MAX_DEPTH = 32  # open elements kept in the tree
MAX_OVERFLOW = 256  # unclosed elements tracked beyond MAX_DEPTH before the page is rejected


@dataclass
class Element:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)


    @cached_property
    def noise(self):
        classes = (self.attrs.get("class") or "").lower().split()
        roles = (self.attrs.get("role") or "").lower().split()
        return bool(NOISE.intersection(classes) or
                    (NOISE | {"navigation", "note"}).intersection(roles))

    @cached_property
    def concealed(self):
        """Hidden by the page itself. Browsers can still find and open "until-found" content."""
        return "hidden" in self.attrs and (
            (self.attrs["hidden"] or "").strip().lower() != "until-found")


def is_noise(node):
    return node.noise


def is_hidden(node):
    return node.tag in HIDDEN | CONTROLS or is_noise(node) or node.concealed


class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Element("root")
        self.stack = [self.root]
        self.title = None
        self.main = None
        self.overflow = []
        self.overflow_counts = Counter()
        self.svg_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "svg":
            self.svg_depth += 1
        if self.svg_depth:
            return
        # HTMLParser leaves optional paragraph and list-item end tags open.
        if tag in BLOCK_TAGS:
            for ancestor in reversed(self.overflow):
                if ancestor == "p":
                    self.handle_endtag("p")
                    break
                if ancestor in PARAGRAPH_BOUNDARIES:
                    break
            else:
                for parent in reversed(self.stack):
                    if parent.tag == "p":
                        self.handle_endtag("p")
                        break
                    if parent.tag in PARAGRAPH_BOUNDARIES:
                        break
        if tag == "li":
            for ancestor in chain(reversed(self.overflow), (node.tag for node in reversed(self.stack))):
                if ancestor in LIST_BOUNDARIES:
                    break
                if ancestor == "li":
                    self.handle_endtag("li")
                    break
        if self.overflow or len(self.stack) >= MAX_DEPTH:
            if tag not in VOID:
                # The scans above walk this list, so an unbounded list is quadratic.
                if len(self.overflow) >= MAX_OVERFLOW:
                    raise ValueError("HTML nesting is too deep")
                self.overflow.append(tag)
                self.overflow_counts[tag] += 1
            return
        node = Element(tag, dict(attrs))
        self.stack[-1].children.append(node)
        ancestors = {parent.tag for parent in self.stack}
        if tag == "title" and self.title is None and "head" in ancestors and not (
            ancestors & (HIDDEN - {"head"})
        ) and not any(is_noise(parent) for parent in self.stack) and not is_noise(node):
            self.title = node
        if (tag in {"article", "main"} and self.main is None and not is_hidden(node)
                and not any(is_hidden(parent) for parent in self.stack)):
            self.main = node
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.svg_depth:
            if tag == "svg":
                self.svg_depth -= 1
            return
        if tag in VOID:
            return
        if self.overflow_counts[tag]:
            while self.overflow:
                ancestor = self.overflow.pop()
                self.overflow_counts[ancestor] -= 1
                if ancestor == tag:
                    break
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.overflow.clear()
                self.overflow_counts.clear()
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not self.overflow and not self.svg_depth:
            self.stack[-1].children.append(data)


def plain(node):
    if isinstance(node, str):
        return node
    if is_hidden(node):
        return ""
    if node.tag == "br":
        return "\n"
    return "".join(plain(child) for child in node.children)


def image_text(node):
    """Join the alt texts of the visible images inside node."""
    if isinstance(node, str) or is_hidden(node):
        return ""
    alt = (node.attrs.get("alt") or "") if node.tag == "img" else ""
    return " ".join(filter(None, [alt.strip(), *(image_text(child) for child in node.children)]))


def inline(node, url):
    if isinstance(node, str):
        normalized = " ".join(node.split())
        if node[:1].isspace():
            normalized = " " + normalized
        if node[-1:].isspace() and node.strip():
            normalized += " "
        return [Text(normalized)]
    if is_hidden(node):
        return []
    if node.tag == "br":
        return [LineBreak()]
    if node.tag == "a":
        if not (node.attrs.get("href") or "").strip():
            # A named anchor such as <a id="notes"> is a position in the page, not a link.
            return [item for child in node.children for item in inline(child, url)]
        text = plain(node)
        return [Link(text if text.strip() else image_text(node) or text, urljoin(url, node.attrs["href"]))]
    if node.tag == "img":
        src = (node.attrs.get("src") or "").strip()
        if "alt" in node.attrs and not (node.attrs["alt"] or "").strip():
            return []  # An empty alt attribute marks a decorative image.
        return [Image(urljoin(url, src), node.attrs.get("alt") or "")] if src else []
    children = [item for child in node.children for item in inline(child, url)]
    if node.tag in {"em", "i"}:
        return [Emphasis(children)]
    if node.tag in {"strong", "b"}:
        return [Strong(children)]
    return children


def contains_blocks(node):
    return isinstance(node, Element) and not is_hidden(node) and (
        node.tag in BLOCK_TAGS
        or any(contains_blocks(child) for child in node.children)
    )


LANGUAGE_CLASS = re.compile(r"(?<!\S)(?:language|lang)-(\S+)")
LANGUAGE_NAMES = {
    "javascript": "js", "typescript": "ts", "shell": "sh", "py": "python", "yml": "yaml",
    "c++": "cpp", "golang": "go", "rs": "rust", "kt": "kotlin",
}


def code_language(node):
    """Read the language-* class that HTML recommends on <pre> or on the <code> inside it."""
    for element in (node, *node.children):
        if isinstance(element, Element) and element.tag in {"pre", "code"}:
            match = LANGUAGE_CLASS.search((element.attrs.get("class") or "").lower())
            if match:
                return LANGUAGE_NAMES.get(match[1], match[1])
    return ""


def ordered_list_start(value):
    match = re.fullmatch(r"\+?0*([0-9]{1,9})", (value or "").strip())
    if match:
        return int(match[1])
    return 1


def blocks(nodes, url):
    result, pending = [], []

    def flush():
        if pending and any(not isinstance(item, Text) or item.text.strip() for item in pending):
            result.append(Paragraph(pending[:]))
        pending.clear()

    for node in nodes:
        if isinstance(node, str):
            pending.extend(inline(node, url))
            continue
        tag = node.tag
        if is_hidden(node):
            continue
        if contains_blocks(node):
            flush()
            if tag in HEADINGS:
                result.append(Heading(int(tag[1]), inline(node, url)))
            elif tag == "pre":
                result.append(CodeBlock(plain(node).strip("\r\n"), code_language(node)))
            elif tag == "blockquote":
                result.append(Quote(blocks(node.children, url)))
            elif tag in {"ul", "ol"}:
                ordered = tag == "ol"
                start = ordered_list_start(node.attrs.get("start")) if ordered else 1
                result.append(ListBlock([
                    blocks(child.children if isinstance(child, Element) and child.tag == "li"
                           else [child], url) for child in node.children
                    if not isinstance(child, str) or child.strip()
                    if not isinstance(child, Element) or not is_hidden(child)
                ], ordered=ordered, start=start))
            else:
                result.extend(blocks(node.children, url))
        else:
            pending.extend(inline(node, url))
    flush()
    return [block for block in result if has_content(block)]


def has_text(inlines):
    return any(
        item.text.strip() if isinstance(item, Text)
        else has_text(item.inlines) if isinstance(item, (Emphasis, Strong))
        else not isinstance(item, LineBreak)
        for item in inlines
    )


def has_content(block):
    """Nested blocks are already filtered, so an empty container holds no blocks."""
    if isinstance(block, (Paragraph, Heading)):
        return has_text(block.inlines)
    if isinstance(block, ListBlock):
        return any(block.items)
    return bool(block.blocks if isinstance(block, Quote) else block.text.strip())


def matches(capture):
    return capture["kind"] == "url"


def extract(capture, ctx):
    url = capture["url"]
    fallback = [Paragraph([Link("Open article", url)])]
    title = fallback_title(url)
    try:
        fetched = ctx.get(url, text_only=True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return Note(title, fallback, warnings=[fetch_warning(exc)])
    try:
        parser = ArticleParser()
        parser.feed(fetched.text)
        parser.close()
        body = blocks((parser.main or parser.root).children, fetched.url or url)
        if not body:
            return Note(title, fallback, warnings=["parse failed: no article content"])
        if parser.title:
            title = "".join(plain(child) for child in parser.title.children).strip() or title
        return Note(title, body)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return Note(title, fallback, warnings=["parse failed: invalid article"])
