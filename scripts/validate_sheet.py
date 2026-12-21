#!/usr/bin/env python3
"""检查 latex-exercise-sheet 生成的 .tex 是否符合规范化结构。

这个脚本在编译前运行，检查的是源码级硬性要求：
  * 模板版本标记、导言区整体（含核心宏和版式参数）没有被换掉或改坏；
  * 单题用 problem，多小问用 problemgroup + subproblem；
  * 没有旧接口 subquestions、没有浮动体、没有手动把小节标题和首题分开；
  * 每个顶层题目都有形如 ``% 原题：7-2-1`` 的源题号映射（全文件唯一）；
  * 每节预期编号、统计数字、图片路径、留白区间；
  * 正文行内注释、占位符和模板示例残留。

编译后的布局、TeX 错误、PDF 书签和实际编号由 check_layout.py 检查。
本脚本只依赖 Python 标准库。
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path


TEMPLATE_VERSION_FALLBACK = "2.2.0"
SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = SKILL_ROOT / "references" / "template.tex"

BLOCK_ENVS = {"problem", "problemgroup", "subproblem"}
VERBATIM_ENVS = {
    "verbatim",
    "verbatim*",
    "Verbatim",
    "Verbatim*",
    "BVerbatim",
    "LVerbatim",
    "lstlisting",
    "minted",
    "comment",
    "filecontents",
    "filecontents*",
}

BEGIN_ENV_RE = re.compile(r"\\begin\s*\{([A-Za-z*]+)\}")
ANY_ENV_RE = re.compile(r"\\(begin|end)\s*\{([^{}]+)\}")
INLINE_VERB_RE = re.compile(r"\\verb\*?([^\sA-Za-z])([^\n]*?)\1")
FLOAT_BEGIN_RE = re.compile(
    r"\\begin\s*\{(figure\*?|table\*?|algorithm\*?|wrapfigure|wraptable|sidewaysfigure|sidewaystable)\}"
)
SPACE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(cm|mm|in|pt|bp)\s*$")
UNIT_TO_CM = {
    "cm": 1.0,
    "mm": 0.1,
    "in": 2.54,
    "pt": 2.54 / 72.27,
    "bp": 2.54 / 72.0,
}
COMMON_MAX_SPACE_CM = 12.0
OPTIONAL_NAME_DATE_RE = re.compile(
    r"\{\\small 姓名：\\underline\{\\hspace\{4\.5cm\}\}\\qquad "
    r"日期：\\underline\{\\hspace\{3\.5cm\}\}\}"
)


def reconfigure_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


@dataclass
class Comment:
    offset: int
    end: int
    line: int
    raw: str
    full_line: bool


@dataclass
class Block:
    env: str
    start: int
    line: int
    arg: str | None
    arg_end: int
    content_start: int
    end: int = 0
    content_end: int = 0
    content: str = ""
    parent: int | None = None
    section_index: int | None = None
    space_raw: str | None = None
    space_cm: float | None = None
    source_id: str | None = None


@dataclass
class Section:
    title: str
    start: int
    end: int
    line: int
    blocks: list[int] = field(default_factory=list)


@dataclass
class ParsedSheet:
    text: str
    clean: str
    line_starts: list[int]
    body_start: int
    body_end: int
    blocks: list[Block]
    sections: list[Section]
    top_level: list[int]
    comments: list[Comment]
    header_calls: list[tuple[int, str | None]]
    errors: list[str]


def line_of(line_starts: list[int], offset: int) -> int:
    return bisect.bisect_right(line_starts, offset)


def is_escaped(text: str, idx: int) -> bool:
    """判断 text[idx] 前是否有奇数个反斜杠。"""
    count = 0
    i = idx - 1
    while i >= 0 and text[i] == "\\":
        count += 1
        i -= 1
    return count % 2 == 1


def skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def read_braced(text: str, pos: int) -> tuple[str, int] | None:
    """text[pos] 应为 '{'；返回 (花括号内容, 右括号之后的偏移)。"""
    if pos >= len(text) or text[pos] != "{":
        return None
    depth = 0
    i = pos
    while i < len(text):
        ch = text[i]
        if ch == "{" and not is_escaped(text, i):
            depth += 1
        elif ch == "}" and not is_escaped(text, i):
            depth -= 1
            if depth == 0:
                return text[pos + 1 : i], i + 1
        i += 1
    return None


def read_bracketed(text: str, pos: int) -> tuple[str, int] | None:
    """text[pos] 应为 '['；返回 (方括号内容, 右括号之后的偏移)。"""
    if pos >= len(text) or text[pos] != "[":
        return None
    brace_depth = 0
    i = pos + 1
    while i < len(text):
        ch = text[i]
        if ch == "{" and not is_escaped(text, i):
            brace_depth += 1
        elif ch == "}" and not is_escaped(text, i) and brace_depth > 0:
            brace_depth -= 1
        elif ch == "]" and not is_escaped(text, i) and brace_depth == 0:
            return text[pos + 1 : i], i + 1
        i += 1
    return None


def _mask_range(chars: list[str], text: str, start: int, end: int) -> None:
    for k in range(start, min(end, len(text))):
        if text[k] != "\n":
            chars[k] = " "


def analyze_source(text: str) -> tuple[str, str, list[int], list[Comment]]:
    """返回 (规范化换行后的原文, 去注释/去 verbatim 的等长源码, 行首表, 注释)。

    clean 与原文等长，所以偏移和行号可以直接对应。注释被替换为空格但换行保留。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    line_starts = [0]
    for match in re.finditer("\n", text):
        line_starts.append(match.end())

    chars = list(text)
    comments: list[Comment] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "%" and not is_escaped(text, i):
            end = text.find("\n", i)
            if end == -1:
                end = n
            line = line_of(line_starts, i)
            line_start = line_starts[line - 1]
            full_line = text[line_start:i].strip() == ""
            comments.append(Comment(i, end, line, text[i:end], full_line))
            _mask_range(chars, text, i, end)
            i = end
            continue

        if text[i] == "\\":
            m = BEGIN_ENV_RE.match(text, i)
            if m and m.group(1) in VERBATIM_ENVS:
                env = m.group(1)
                end_re = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}")
                em = end_re.search(text, m.end())
                end = em.end() if em else n
                _mask_range(chars, text, i, end)
                i = end
                continue
            mv = INLINE_VERB_RE.match(text, i)
            if mv:
                _mask_range(chars, text, i, mv.end())
                i = mv.end()
                continue
        i += 1

    return text, "".join(chars), line_starts, comments


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def parse_sheet(source: str) -> ParsedSheet:
    """解析题目结构；返回结构、源码级解析错误和给 check_layout 用的预期编号。"""
    text, clean, line_starts, comments = analyze_source(source)
    errors: list[str] = []
    blocks: list[Block] = []
    sections: list[Section] = []
    header_calls: list[tuple[int, str | None]] = []
    empty = ParsedSheet(text, clean, line_starts, 0, 0, blocks, sections, [], comments, header_calls, errors)

    begin_doc = re.search(r"\\begin\s*\{document\}", clean)
    end_doc = re.search(r"\\end\s*\{document\}", clean)
    if not begin_doc or not end_doc or end_doc.start() < begin_doc.end():
        errors.append("缺少成对的 \\begin{document} ... \\end{document}")
        return empty

    body_start = begin_doc.end()
    body_end = end_doc.start()
    empty.body_start = body_start
    empty.body_end = body_end
    body = clean[body_start:body_end]

    # 标题命令
    for m in re.finditer(r"\\exerciseheader\b", body):
        absolute = body_start + m.start()
        pos = skip_ws(clean, body_start + m.end())
        # 2.2.0 起可在标题前写可选的 [副标题]；不写时仍兼容单参数调用。
        if pos < body_end and clean[pos] == "[":
            optional = read_bracketed(clean, pos)
            if optional is None:
                errors.append(
                    f"第 {line_of(line_starts, absolute)} 行：\\exerciseheader 的副标题缺少右方括号 ]"
                )
                header_calls.append((absolute, None))
                continue
            _, pos = optional
            pos = skip_ws(clean, pos)
        res = read_braced(clean, pos)
        if res is None:
            errors.append(f"第 {line_of(line_starts, absolute)} 行：\\exerciseheader 缺少 {{标题}} 参数")
            header_calls.append((absolute, None))
        else:
            title, _ = res
            header_calls.append((absolute, title.strip()))

    # 小节标题
    for m in re.finditer(r"\\exercisesection\b", body):
        absolute = body_start + m.start()
        pos = skip_ws(clean, body_start + m.end())
        res = read_braced(clean, pos)
        line = line_of(line_starts, absolute)
        if res is None:
            errors.append(f"第 {line} 行：\\exercisesection 缺少 {{标题}} 参数")
            sections.append(Section("", absolute, body_start + m.end(), line))
            continue
        title, end = res
        if not title.strip():
            errors.append(f"第 {line} 行：\\exercisesection 的标题为空")
        sections.append(Section(title.strip(), absolute, end, line))

    # 环境扫描（从 document 正文开始，不包含 document 环境本身）
    stack: list[str] = []
    block_stack: list[int] = []

    def finish_block(
        index: int, content_end: int, span_end: int | None = None
    ) -> None:
        block = blocks[index]
        block.content_end = max(block.start, content_end)
        block.end = max(block.start, span_end if span_end is not None else content_end)
        block.content = clean[block.content_start : block.content_end]

    for m in ANY_ENV_RE.finditer(body):
        kind = m.group(1)
        env = m.group(2).strip()
        absolute = body_start + m.start()
        line = line_of(line_starts, absolute)

        if kind == "begin":
            if env in BLOCK_ENVS:
                pos = skip_ws(clean, body_start + m.end())
                res = read_braced(clean, pos)
                arg: str | None = None
                arg_end = body_start + m.end()
                if res is None:
                    errors.append(
                        f"第 {line} 行：\\begin{{{env}}} 缺少以 {{...}} 包裹的"
                        + ("题干" if env == "problemgroup" else "留白高度")
                    )
                else:
                    arg, arg_end = res
                parent = block_stack[-1] if block_stack else None
                block = Block(
                    env=env,
                    start=absolute,
                    line=line,
                    arg=arg,
                    arg_end=arg_end,
                    content_start=arg_end,
                    parent=parent,
                )
                block_index = len(blocks)
                blocks.append(block)

                if env in ("problem", "problemgroup"):
                    if block_stack:
                        errors.append(
                            f"第 {line} 行：{env} 不能嵌套在 "
                            f"{blocks[block_stack[-1]].env} 内"
                        )
                    elif stack:
                        errors.append(
                            f"第 {line} 行：顶层 {env} 不应包在环境 {stack[-1]} 内"
                        )
                else:  # subproblem
                    nearest = block_stack[-1] if block_stack else None
                    if nearest is None or blocks[nearest].env != "problemgroup":
                        errors.append(
                            f"第 {line} 行：subproblem 必须直接放在 problemgroup 内"
                        )
                    elif stack and stack[-1] != "problemgroup":
                        errors.append(
                            f"第 {line} 行：subproblem 必须直接放在 problemgroup 内，"
                            f"当前外层环境是 {stack[-1]}"
                        )

                stack.append(env)
                block_stack.append(block_index)
            else:
                stack.append(env)
            continue

        # kind == "end"
        if stack and stack[-1] == env:
            stack.pop()
            if env in BLOCK_ENVS and block_stack:
                finish_block(
                    block_stack.pop(), absolute, body_start + m.end()
                )
            continue

        if env in stack:
            index = len(stack) - 1 - stack[::-1].index(env)
            unclosed = stack[index + 1 :]
            if unclosed:
                errors.append(
                    f"第 {line} 行：\\end{{{env}}} 之前有未闭合的环境："
                    + "、".join(reversed(unclosed))
                )
            while len(stack) > index:
                closing = stack.pop()
                if closing in BLOCK_ENVS and block_stack:
                    finish_block(
                        block_stack.pop(), absolute, body_start + m.end()
                    )
        else:
            errors.append(f"第 {line} 行：多余的 \\end{{{env}}}")

    if stack:
        errors.append("存在未闭合的环境：" + "、".join(reversed(stack)))
        while block_stack:
            finish_block(block_stack.pop(), body_end)

    # 把顶层块和小节关联起来
    section_offsets = [section.start for section in sections]
    for block in blocks:
        si = bisect.bisect_right(section_offsets, block.start) - 1
        block.section_index = si if si >= 0 else None

    top_level = [i for i, block in enumerate(blocks) if block.parent is None]
    for si, section in enumerate(sections):
        section.blocks = [
            i for i in top_level if blocks[i].section_index == si
        ]
        for block in blocks:
            if block.start <= section.start < max(block.end, block.start):
                errors.append(
                    f"第 {section.line} 行：\\exercisesection{{...}} 位于题目块内部"
                )
                break
        if not section.blocks:
            errors.append(f"第 {section.line} 行：小节“{section.title}”后没有题目")

    parsed = ParsedSheet(
        text=text,
        clean=clean,
        line_starts=line_starts,
        body_start=body_start,
        body_end=body_end,
        blocks=blocks,
        sections=sections,
        top_level=top_level,
        comments=comments,
        header_calls=header_calls,
        errors=errors,
    )
    return parsed


def numbering_buckets(parsed: ParsedSheet) -> list[dict[str, object]]:
    """返回 PDF 中应出现的顶层题号序列（按小节分桶，每桶从 1 开始）。"""
    buckets: list[dict[str, object]] = []
    leading = [
        i for i in parsed.top_level if parsed.blocks[i].section_index is None
    ]
    if leading:
        buckets.append(
            {
                "title": None,
                "blocks": leading,
                "numbers": list(range(1, len(leading) + 1)),
            }
        )
    for si, section in enumerate(parsed.sections):
        buckets.append(
            {
                "title": section.title,
                "blocks": list(section.blocks),
                "numbers": list(range(1, len(section.blocks) + 1)),
            }
        )
    return buckets


def read_template_version(template_path: Path = TEMPLATE_PATH) -> str | None:
    try:
        text = template_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    match = re.search(
        r"^%\s*latex-exercise-sheet-template:\s*(\S+)\s*$", text, re.M
    )
    return match.group(1) if match else None


PKG_RE = re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^{}]+)\}")


def _usepackage_names(preamble: str) -> set[str]:
    result: set[str] = set()
    for match in PKG_RE.finditer(preamble):
        for item in match.group(1).split(","):
            if item.strip():
                result.add(item.strip())
    return result


def _remove_extra_usepackage_commands(
    preamble: str, baseline: set[str]
) -> str:
    """去掉源文件里的额外 usepackage，保留基线宏包，供导言区整体比较。"""
    edits: list[tuple[int, int, str]] = []
    for match in PKG_RE.finditer(preamble):
        names = [item.strip() for item in match.group(1).split(",") if item.strip()]
        remaining = [name for name in names if name in baseline]
        if len(remaining) == len(names):
            continue
        if remaining:
            edits.append((match.start(1), match.end(1), ",".join(remaining)))
        else:
            edits.append((match.start(), match.end(), ""))
    result = preamble
    for start, end, replacement in reversed(edits):
        result = result[:start] + replacement + result[end:]
    return result


def _normalise_template_code(code: str) -> str:
    code = OPTIONAL_NAME_DATE_RE.sub(" ", code)
    return re.sub(r"\s+", " ", code).strip()


def _first_difference_hint(source: str, expected: str) -> str:
    limit = min(len(source), len(expected))
    index = 0
    while index < limit and source[index] == expected[index]:
        index += 1
    return source[max(0, index - 25) : index + 70]


def _check_template(text: str, parsed: ParsedSheet, errors: list[str]) -> str | None:
    expected = read_template_version() or TEMPLATE_VERSION_FALLBACK
    preamble = parsed.clean[: parsed.body_start] if parsed.body_start else parsed.clean
    original_prefix = text[: parsed.body_start] if parsed.body_start else text
    marker = re.search(
        r"^%\s*latex-exercise-sheet-template:\s*(\S+)\s*$", original_prefix, re.M
    )
    found = marker.group(1) if marker else None
    if found is None:
        errors.append(
            "缺少模板版本标记 `% latex-exercise-sheet-template: "
            f"{expected}`；请从当前 references/template.tex 重新生成，"
            "不要复用旧模板或旧生成文件。"
        )
    elif found != expected:
        errors.append(
            f"模板版本为 {found}，当前技能要求 {expected}；请基于当前模板重新生成。"
        )

    class_match = re.search(
        r"\\documentclass\s*\[([^\]]*)\]\s*\{ctexart\}", preamble
    )
    if not class_match:
        errors.append("文档类必须是 \\documentclass[11pt,a4paper,UTF8]{ctexart}")
    else:
        options = {item.strip() for item in class_match.group(1).split(",")}
        missing = {"11pt", "a4paper", "UTF8"} - options
        if missing:
            errors.append(
                "文档类选项与模板不一致，缺少：" + "、".join(sorted(missing))
            )

    geometry = re.search(
        r"\\usepackage\s*\[([^\]]*)\]\s*\{geometry\}", preamble
    )
    if not geometry:
        errors.append("缺少模板的 geometry 页边距设置")
    else:
        options = {
            item.strip() for item in geometry.group(1).split(",") if item.strip()
        }
        for required in ("margin=2.2cm", "top=2.0cm", "bottom=2.0cm"):
            if required not in options:
                errors.append(
                    f"geometry 页边距与模板不一致，缺少 {required}；不要改小页边距。"
                )
                break

    hyperref = re.search(
        r"\\usepackage\s*\[([^\]]*)\]\s*\{hyperref\}", preamble
    )
    if not hyperref:
        errors.append("缺少带 bookmarks 选项的 hyperref 宏包，PDF 书签会失效")
    else:
        options = {
            item.strip() for item in hyperref.group(1).split(",") if item.strip()
        }
        if "bookmarks=true" not in options:
            errors.append("hyperref 必须保留 bookmarks=true 选项")

    core_checks = [
        (r"\\newcommand\s*\{\\exerciseheader\}\s*\[\d*\]\s*\[\]", "\\exerciseheader 宏（带可选副标题）"),
        (r"\\if\\relax\\detokenize\{#1\}\\relax", "副标题空值判断"),
        (r"\\newif\\ifpendingexercisesection", "待输出小节标题开关"),
        (r"\\newcommand\s*\{\\exercisesection\}", "\\exercisesection 宏"),
        (r"\\newcommand\s*\{\\printsectionsheading\}", "\\printsectionsheading 宏"),
        (r"\\pdfbookmark\s*\[1\]", "\\pdfbookmark[1] 一级书签"),
        (r"\\newenvironment\s*\{problem\}", "problem 环境"),
        (r"\\newenvironment\s*\{problemgroup\}", "problemgroup 环境"),
        (r"\\newenvironment\s*\{subproblem\}", "subproblem 环境"),
        (r"\\newif\\iffirstsubproblem", "子问题首块标记"),
        (r"\\setcounter\s*\{problemno\}\s*\{0\}", "小节重置 problemno 的代码"),
        (r"\\newwrite\\exsheetaudit", "编号审计写文件流"),
        (r"\\exsheetauditline\{SECTION\}", "小节编号审计记录"),
        (r"\\exsheetauditline\{PROBLEM\|\\theproblemno\}", "题号审计记录"),
    ]
    for pattern, label in core_checks:
        if not re.search(pattern, preamble):
            errors.append(f"模板核心结构缺失：{label}")

    # 导言区必须逐字基于当前模板：允许额外宏包以 \usepackage 形式最小添加，
    # 允许按需删除姓名/日期行；其它任何改动（\geometry、\linespread、追加或
    # 重定义题目环境等）都会在这里被发现。
    try:
        template_source = TEMPLATE_PATH.read_text(encoding="utf-8-sig")
    except OSError:
        template_source = None
    if template_source is not None:
        _, template_clean, _, _ = analyze_source(template_source)
        template_begin = re.search(r"\\begin\s*\{document\}", template_clean)
        source_begin = re.search(r"\\begin\s*\{document\}", parsed.clean)
        if template_begin and source_begin:
            template_preamble = template_clean[: template_begin.start()]
            source_preamble = parsed.clean[: source_begin.start()]
            baseline = _usepackage_names(template_preamble)
            source_without_extra = _remove_extra_usepackage_commands(
                source_preamble, baseline
            )
            source_norm = _normalise_template_code(source_without_extra)
            template_norm = _normalise_template_code(template_preamble)
            if source_norm != template_norm:
                hint = _first_difference_hint(source_norm, template_norm)
                errors.append(
                    "模板导言区与当前 references/template.tex 不一致："
                    "不要在导言区追加或修改版式参数、核心宏或额外定义；"
                    "只允许单独添加额外 \\usepackage 并按需删除姓名/日期行。"
                    f"首个差异附近：…{hint}…"
                )

    return found


def _check_extra_packages(
    parsed: ParsedSheet, warnings: list[str]
) -> None:
    try:
        tpl_text = TEMPLATE_PATH.read_text(encoding="utf-8-sig")
    except OSError:
        return
    tpl_pre = tpl_text.split("\\begin{document}", 1)[0]
    pkg_re = re.compile(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^{}]+)\}")

    def packages(preamble: str) -> set[str]:
        result: set[str] = set()
        for m in pkg_re.finditer(preamble):
            for item in m.group(1).split(","):
                if item.strip():
                    result.add(item.strip())
        return result

    baseline = packages(tpl_pre)
    preamble = parsed.clean[: parsed.body_start] if parsed.body_start else ""
    extra = sorted(packages(preamble) - baseline)
    if not extra:
        return
    preamble_comments = " ".join(
        comment.raw
        for comment in parsed.comments
        if comment.offset < (parsed.body_start or len(parsed.clean))
    )
    for package in extra:
        if package not in preamble_comments and "额外宏包" not in preamble_comments:
            warnings.append(
                f"检测到额外宏包 {package}；请确认已在文件头注释说明（技能要求最小添加并注明）。"
            )


def _check_source_map(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
    *,
    allow_missing: bool,
    mapping: list[dict[str, object]],
) -> None:
    mapping_comments: list[tuple[Comment, str]] = []
    for comment in parsed.comments:
        if not (parsed.body_start <= comment.offset < parsed.body_end):
            continue
        if not comment.full_line:
            continue
        m = re.match(r"^%\s*原题\s*[:：]\s*(.*?)\s*$", comment.raw)
        if m:
            source_id = m.group(1).strip()
            mapping_comments.append((comment, source_id))
            if not source_id:
                errors.append(f"第 {comment.line} 行：原题映射为空")

    used: set[int] = set()
    seen_ids: dict[str, int] = {}
    mapping_ok = True
    for block_index in parsed.top_level:
        block = parsed.blocks[block_index]
        candidates = []
        for comment, source_id in mapping_comments:
            if comment.offset < block.start and not parsed.clean[
                comment.offset : block.start
            ].strip():
                candidates.append((comment, source_id))
        if not candidates:
            mapping_ok = False
            if allow_missing:
                warnings.append(
                    f"第 {block.line} 行：{block.env} 缺少源题号映射 "
                    "（--allow-missing-source-map 已允许）"
                )
            else:
                errors.append(
                    f"第 {block.line} 行：{block.env} 前缺少源题号映射注释；"
                    "请写 `% 原题：<源题号>`（problemgroup 只需在组前写一次）。"
                )
            continue
        if len(candidates) > 1:
            errors.append(
                f"第 {block.line} 行：{block.env} 前有多个源题号映射注释，只能保留一个。"
            )
        comment, source_id = candidates[-1]
        used.add(comment.offset)
        if source_id:
            block.source_id = source_id
        mapping.append(
            {
                "block_line": block.line,
                "env": block.env,
                "source_id": source_id,
                "map_line": comment.line,
            }
        )
        if source_id:
            if source_id in seen_ids:
                errors.append(
                    f"第 {comment.line} 行：源题号“{source_id}”重复"
                    f"（首次出现在第 {seen_ids[source_id]} 行）。"
                )
            else:
                seen_ids[source_id] = comment.line

    for comment, source_id in mapping_comments:
        if comment.offset not in used:
            warnings.append(
                f"第 {comment.line} 行：源题号映射“{source_id}”没有紧邻一个顶层 "
                "problem/problemgroup；子问题自动继承父题映射，无需单独写。"
            )
    if not mapping_ok and not parsed.top_level:
        warnings.append("文件中没有 problem 或 problemgroup，无法建立源题号映射。")

    # 常见错误：把同一原题的 1(1)、1(2)... 各自写成独立顶层题目。
    # 这类源题号应合并成一个 problemgroup + 多个 subproblem。
    subpart_re = re.compile(r"^(.*?)\s*[（(]\s*(\d+)\s*[)）]\s*$")
    subpart_groups: dict[str, list[tuple[str, int]]] = {}
    for entry in mapping:
        source_id = str(entry.get("source_id") or "")
        m = subpart_re.match(source_id)
        if m and m.group(1).strip():
            subpart_groups.setdefault(m.group(1).strip(), []).append(
                (source_id, int(entry.get("map_line", 0)))
            )
    for base, items in subpart_groups.items():
        if len(items) < 2:
            continue
        examples = "、".join(f"`{name}`" for name, _ in items[:4])
        line = items[0][1]
        errors.append(
            f"第 {line} 行起：源题号 {examples} 带有小问标号，看起来属于同一道原题"
            f"（{base}），却被列为多个独立顶层题目；必须改用 problemgroup + "
            "subproblem，小问自动编号为 (1)(2)...。"
        )


def _check_summary(
    parsed: ParsedSheet,
    stats: dict[str, int],
    errors: list[str],
    warnings: list[str],
    *,
    allow_missing: bool,
) -> None:
    fields = {
        "original_total": ("原题总数", "original_total"),
        "subproblem_total": ("小问块总数", "subproblem_total"),
        "answer_block_total": ("作答块总数", "answer_block_total"),
    }
    found: dict[str, list[tuple[int, int]]] = {key: [] for key in fields}
    for comment in parsed.comments:
        raw = comment.raw
        for key, (label, _) in fields.items():
            pattern = re.compile(label + r"\s*[:：=]\s*(\d+)")
            for m in pattern.finditer(raw):
                found[key].append((int(m.group(1)), comment.line))

    missing: list[str] = []
    for key, (label, _) in fields.items():
        values = {value for value, _ in found[key]}
        if not values:
            missing.append(label)
            continue
        if len(values) > 1:
            lines = "、".join(str(line) for _, line in found[key])
            errors.append(
                f"统计字段“{label}”出现互相矛盾的值 {sorted(values)}（第 {lines} 行）。"
            )
            continue
        value = next(iter(values))
        expected = stats[key]
        if value != expected:
            line = found[key][0][1]
            errors.append(
                f"第 {line} 行：{label} 写为 {value}，实际为 {expected}；"
                "替换或增删题目后必须同步更新统计。"
            )
    if missing:
        text = "、".join(missing)
        if allow_missing:
            warnings.append(
                f"缺少统计字段：{text}（--allow-missing-summary 已允许）"
            )
        else:
            errors.append(
                f"缺少统计字段：{text}。请在文件末尾写 "
                "`% 原题总数：N；小问块总数：M；作答块总数：K`。"
            )


def _check_spaces(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
    *,
    min_space_cm: float,
    max_space_cm: float,
) -> None:
    for block in parsed.blocks:
        if block.env not in ("problem", "subproblem"):
            continue
        if block.arg is None:
            continue
        m = SPACE_RE.match(block.arg)
        if not m:
            errors.append(
                f"第 {block.line} 行：无法解析留白高度“{block.arg}”；"
                "请写成 {2.5cm}、{10mm} 等明确的长度。"
            )
            continue
        block.space_raw = block.arg
        block.space_cm = float(m.group(1)) * UNIT_TO_CM[m.group(2)]
        if block.space_cm < min_space_cm:
            errors.append(
                f"第 {block.line} 行：{block.env} 留白 {block.space_cm:g}cm "
                f"低于下限 {min_space_cm:g}cm；作答空间优先，不要压缩留白。"
            )
        elif block.space_cm > max_space_cm:
            errors.append(
                f"第 {block.line} 行：{block.env} 留白 {block.space_cm:g}cm "
                f"超过单块上限 {max_space_cm:g}cm，可能无法放入一页正文；"
                "请调整结构（多小问用 problemgroup + subproblem）或确认后用 "
                "--max-space-cm 显式放宽。"
            )
        elif block.space_cm > COMMON_MAX_SPACE_CM:
            warnings.append(
                f"第 {block.line} 行：{block.env} 留白 {block.space_cm:g}cm "
                f"超过常用上限 {COMMON_MAX_SPACE_CM:g}cm，请确认确有需要并在交付中说明。"
            )


def _check_content(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
) -> None:
    for block in parsed.blocks:
        if block.env == "problem":
            if not block.content.strip():
                errors.append(f"第 {block.line} 行：problem 的题干为空。")
            if block.arg is None or not block.arg.strip():
                errors.append(f"第 {block.line} 行：problem 缺少留白高度参数。")
        elif block.env == "subproblem":
            if not block.content.strip():
                errors.append(f"第 {block.line} 行：subproblem 的题干为空。")
            if block.arg is None or not block.arg.strip():
                errors.append(f"第 {block.line} 行：subproblem 缺少留白高度参数。")

    for gi, group in enumerate(parsed.blocks):
        if group.env != "problemgroup":
            continue
        if group.arg is None or not group.arg.strip():
            errors.append(f"第 {group.line} 行：problemgroup 的共享题干为空。")
        children = sorted(
            (b for b in parsed.blocks if b.parent == gi),
            key=lambda b: b.start,
        )
        subproblems = [b for b in children if b.env == "subproblem"]
        if not subproblems:
            errors.append(
                f"第 {group.line} 行：problemgroup 内没有 subproblem；"
                "多小问必须拆成多个独立 subproblem。"
            )
        # problemgroup 内、subproblem 之外不应有多余正文
        stray_parts: list[str] = []
        cursor = group.content_start
        for child in children:
            if child.start > cursor:
                stray_parts.append(parsed.clean[cursor : child.start])
            cursor = max(cursor, child.end)
        if group.content_end > cursor:
            stray_parts.append(parsed.clean[cursor : group.content_end])
        if "".join(stray_parts).strip():
            warnings.append(
                f"第 {group.line} 行：problemgroup 内存在不属于任何 subproblem 的正文；"
                "共享题干应放进 problemgroup 的参数里，小问内容分别放进 subproblem。"
            )


def _check_floats(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
) -> None:
    body = parsed.clean[parsed.body_start : parsed.body_end]
    for m in FLOAT_BEGIN_RE.finditer(body):
        absolute = parsed.body_start + m.start()
        env = m.group(1)
        line = line_of(parsed.line_starts, absolute)
        owner = None
        for block in parsed.blocks:
            if block.start <= absolute < max(block.end, block.start):
                if owner is None or block.start >= owner.start:
                    owner = block
        if owner is not None:
            errors.append(
                f"第 {line} 行：在 {owner.env}（第 {owner.line} 行）内使用了浮动环境 "
                f"{env}，会导致 Float(s) lost；请改用非浮动写法"
                "（center + \\includegraphics，或 tabular/tabularx + \\captionof）。"
            )
        else:
            warnings.append(
                f"第 {line} 行：浮动环境 {env} 不在题目块内；确认不会影响布局。"
            )


def _check_images(
    parsed: ParsedSheet,
    tex_path: Path,
    errors: list[str],
    warnings: list[str],
) -> None:
    clean = parsed.clean
    body_start, body_end = parsed.body_start, parsed.body_end
    for m in re.finditer(r"\\includegraphics\*?(?![A-Za-z])", clean[body_start:body_end]):
        absolute = body_start + m.start()
        line = line_of(parsed.line_starts, absolute)
        pos = body_start + m.end()
        while True:
            pos = skip_ws(clean, pos)
            if pos < body_end and clean[pos] == "[":
                close = clean.find("]", pos + 1)
                if close == -1 or close >= body_end:
                    break
                pos = close + 1
            else:
                break
        pos = skip_ws(clean, pos)
        res = read_braced(clean, pos)
        if res is None:
            errors.append(
                f"第 {line} 行：无法解析 \\includegraphics 的图片路径。"
            )
            continue
        path_text, _ = res
        path_text = path_text.strip()
        if not path_text:
            errors.append(f"第 {line} 行：\\includegraphics 的图片路径为空。")
            continue
        if re.match(r"https?://", path_text, re.I):
            warnings.append(
                f"第 {line} 行：\\includegraphics 使用远程地址；题目依赖的图片应复制到 assets/ 后再引用。"
            )
            continue
        if "\\" in path_text or "#" in path_text:
            warnings.append(
                f"第 {line} 行：图片路径含宏或参数 {path_text}，无法静态验证是否存在。"
            )
            continue
        filesystem_path = path_text.replace("\\_", "_")
        candidate = Path(filesystem_path)
        if not candidate.is_absolute():
            candidate = tex_path.resolve().parent / candidate
        candidates = [candidate]
        if candidate.suffix == "":
            candidates = [
                candidate.with_suffix(ext)
                for ext in (".pdf", ".png", ".jpg", ".jpeg", ".eps")
            ]
        if not any(path.exists() for path in candidates):
            errors.append(
                f"第 {line} 行：图片不存在：{path_text}"
                f"（按 {tex_path.name} 所在目录解析）。"
            )


def _check_escaping(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
) -> None:
    for comment in parsed.comments:
        if not (parsed.body_start <= comment.offset < parsed.body_end):
            continue
        if comment.full_line:
            continue
        errors.append(
            f"第 {comment.line} 行：正文中出现行内注释（% 之后的内容会被 LaTeX "
            "当作注释）。如果这里原本是正文中的百分号，请写成 \\%；如果确实需要"
            "注释，请把注释移到单独一行（映射、待确认等元数据注释必须单独成行）。"
        )

    for comment in parsed.comments:
        if "待确认" not in comment.raw:
            continue
        # 只有正文中的待确认标记参与提示
        if parsed.body_start <= comment.offset < parsed.body_end:
            warnings.append(f"第 {comment.line} 行：待确认标记：{comment.raw.strip()}")


def _check_pagebreaks(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
) -> None:
    pagebreak_re = re.compile(
        r"\\(?:newpage|clearpage|cleardoublepage|pagebreak)\b"
    )
    for section in parsed.sections:
        if not section.blocks:
            continue
        first = parsed.blocks[section.blocks[0]]
        region = parsed.clean[section.end : first.start]
        if pagebreak_re.search(region):
            errors.append(
                f"第 {section.line} 行：\\exercisesection{{...}} 与第一题之间"
                "不能手动使用 \\newpage/\\clearpage/\\pagebreak；标题必须跟随第一题。"
            )
    for block in parsed.blocks:
        if block.env not in ("problem", "subproblem"):
            continue
        if pagebreak_re.search(block.content):
            warnings.append(
                f"第 {block.line} 行：{block.env} 内出现手动分页命令；"
                "这会破坏不可分页块，请确认。"
            )


def _check_misc(
    parsed: ParsedSheet,
    errors: list[str],
    warnings: list[str],
) -> None:
    body = parsed.clean[parsed.body_start : parsed.body_end]
    if re.search(
        r"\\(?:begin|end)\s*\{subquestions\}", body
    ):
        errors.append(
            "发现旧接口 subquestions；新生成文件必须改用 problemgroup + subproblem。"
        )

    # 标题命令必须唯一，且在所有小节/题目之前。
    if not parsed.header_calls:
        errors.append("缺少 \\exerciseheader{...} 标题命令。")
    elif len(parsed.header_calls) > 1:
        errors.append(
            f"找到 {len(parsed.header_calls)} 个 \\exerciseheader；只应保留一个。"
        )
    for offset, title in parsed.header_calls:
        if title is not None and not title:
            errors.append(
                f"第 {line_of(parsed.line_starts, offset)} 行：\\exerciseheader 标题为空。"
            )
    if parsed.header_calls:
        first_header = min(offset for offset, _ in parsed.header_calls)
        candidates: list[int] = []
        if parsed.sections:
            candidates.append(min(section.start for section in parsed.sections))
        if parsed.top_level:
            candidates.append(min(parsed.blocks[i].start for i in parsed.top_level))
        if candidates and first_header > min(candidates):
            errors.append("\\exerciseheader{...} 必须写在所有小节和题目之前。")

    if not parsed.top_level:
        errors.append("文件中没有 problem 或 problemgroup；至少需要一道题。")

    # 若使用了 \captionof，必须加载 caption（或 capt-of）。
    if re.search(r"\\captionof\b", body):
        preamble = parsed.clean[: parsed.body_start]
        if not re.search(
            r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{[^{}]*(?:caption|capt-of)[^{}]*\}",
            preamble,
        ):
            errors.append(
                "使用了 \\captionof，但导言区没有加载 caption（或 capt-of）宏包；"
                "请最小添加 \\usepackage{caption} 并在文件头注释说明。"
            )

    # 示例残留
    example_snippets = (
        "计算 $\\displaystyle\\int_0^1 (3x^2+2x)\\,\\mathrm{d}x$。",
        "已知函数 $f(x)=x^3-3x+1$，求它的单调区间与极值。",
    )
    for snippet in example_snippets:
        if snippet in body:
            errors.append("仍保留模板示例题；请替换为实际题目。")
            break
    for token in ("待补充", "待填写", "占位符", "TODO", "TBD", "FIXME"):
        if token in ("TODO", "TBD", "FIXME"):
            body_pattern = re.compile(
                r"(?<![A-Za-z])" + re.escape(token) + r"(?![A-Za-z])"
            )
            in_body = bool(body_pattern.search(body))
            in_comment = any(
                body_pattern.search(comment.raw) for comment in parsed.comments
            )
        else:
            in_body = token in body
            in_comment = any(token in comment.raw for comment in parsed.comments)
        if in_body:
            errors.append(f"正文中仍含占位提示“{token}”，请替换为实际内容。")
        elif in_comment:
            errors.append(
                f"注释中仍含占位提示“{token}”，请清理；未定内容改用 `% 待确认：...`。"
            )

    if not parsed.sections:
        # 没有分节时也允许生成，但提醒无法生成 PDF 书签。
        pass


def _make_stats(parsed: ParsedSheet) -> dict[str, int]:
    problem_total = sum(1 for block in parsed.blocks if block.env == "problem")
    group_total = sum(
        1 for block in parsed.blocks if block.env == "problemgroup"
    )
    subproblem_total = sum(
        1 for block in parsed.blocks if block.env == "subproblem"
    )
    spaces = [
        block.space_cm
        for block in parsed.blocks
        if block.space_cm is not None
    ]
    return {
        "original_total": len(parsed.top_level),
        "problem_total": problem_total,
        "group_total": group_total,
        "subproblem_total": subproblem_total,
        "answer_block_total": problem_total + subproblem_total,
        "section_count": len(parsed.sections),
        "space_min_cm": round(min(spaces), 2) if spaces else 0.0,
        "space_max_cm": round(max(spaces), 2) if spaces else 0.0,
    }


def validate(
    tex_path: Path,
    *,
    min_space_cm: float = 2.5,
    max_space_cm: float = 18.0,
    allow_missing_source_map: bool = False,
    allow_missing_summary: bool = False,
) -> tuple[dict[str, object], list[str], list[str]]:
    text = read_text(tex_path)
    parsed = parse_sheet(text)
    errors = list(parsed.errors)
    warnings: list[str] = []

    version = _check_template(text, parsed, errors)
    _check_extra_packages(parsed, warnings)
    mapping: list[dict[str, object]] = []
    _check_source_map(
        parsed,
        errors,
        warnings,
        allow_missing=allow_missing_source_map,
        mapping=mapping,
    )
    _check_spaces(
        parsed,
        errors,
        warnings,
        min_space_cm=min_space_cm,
        max_space_cm=max_space_cm,
    )
    _check_content(parsed, errors, warnings)
    _check_floats(parsed, errors, warnings)
    _check_images(parsed, tex_path, errors, warnings)
    _check_escaping(parsed, errors, warnings)
    _check_pagebreaks(parsed, errors, warnings)
    _check_misc(parsed, errors, warnings)

    stats = _make_stats(parsed)
    _check_summary(
        parsed,
        stats,
        errors,
        warnings,
        allow_missing=allow_missing_summary,
    )

    sections_report: list[dict[str, object]] = []
    for si, section in enumerate(parsed.sections):
        sections_report.append(
            {
                "index": si + 1,
                "title": section.title,
                "line": section.line,
                "top_level_problems": len(section.blocks),
                "answer_blocks": sum(
                    1
                    for i in section.blocks
                    for j in ([i] + [
                        k
                        for k, b in enumerate(parsed.blocks)
                        if b.parent == i
                    ])
                    if parsed.blocks[j].env in ("problem", "subproblem")
                ),
                "expected_numbers": list(range(1, len(section.blocks) + 1)),
            }
        )
    leading_count = sum(
        1 for i in parsed.top_level if parsed.blocks[i].section_index is None
    )
    if leading_count and parsed.sections:
        warnings.append(
            f"第一个 \\exercisesection 之前有 {leading_count} 道题；这些题编号从 1 开始，"
            "进入第一小节后会再次从 1 开始。请确认这是有意安排。"
        )

    report: dict[str, object] = {
        "tex": str(tex_path),
        "ok": not errors,
        "template_version": version,
        "stats": stats,
        "sections": sections_report,
        "source_map": mapping,
        "errors": errors,
        "warnings": warnings,
    }
    return report, errors, warnings


def main() -> int:
    reconfigure_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tex", type=Path, help="要检查的 .tex 源码")
    parser.add_argument(
        "--min-space-cm",
        type=float,
        default=2.5,
        help="problem/subproblem 留白下限（cm），默认 2.5",
    )
    parser.add_argument(
        "--max-space-cm",
        type=float,
        default=18.0,
        help="problem/subproblem 留白硬上限（cm），默认 18",
    )
    parser.add_argument(
        "--allow-missing-source-map",
        action="store_true",
        help="把缺少源题号映射降级为提示（仅用于迁移旧文件，新生成文件不要用）",
    )
    parser.add_argument(
        "--allow-missing-summary",
        action="store_true",
        help="把缺少统计行降级为提示（仅用于迁移旧文件）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args()

    if not args.tex.exists():
        print(f"找不到 .tex：{args.tex}", file=sys.stderr)
        return 2
    try:
        report, errors, warnings = validate(
            args.tex,
            min_space_cm=args.min_space_cm,
            max_space_cm=args.max_space_cm,
            allow_missing_source_map=args.allow_missing_source_map,
            allow_missing_summary=args.allow_missing_summary,
        )
    except UnicodeDecodeError:
        print(
            f"无法按 UTF-8 读取 {args.tex}；请将文件保存为 UTF-8 后重试。",
            file=sys.stderr,
        )
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if not errors else 1

    stats = report["stats"]
    print(f"文件：{args.tex}")
    print(
        f"模板版本：{report.get('template_version') or '未识别'}；"
        f"原题 {stats['original_total']}（单题 {stats['problem_total']} + "
        f"多小问组 {stats['group_total']}）；小问块 {stats['subproblem_total']}；"
        f"作答块 {stats['answer_block_total']}；小节 {stats['section_count']}。"
    )
    if stats["space_min_cm"] or stats["space_max_cm"]:
        print(
            f"单块留白：{stats['space_min_cm']:g}–{stats['space_max_cm']:g} cm"
            f"（默认允许 {args.min_space_cm:g}–{args.max_space_cm:g} cm）。"
        )
    for section in report["sections"]:
        nums = section["expected_numbers"]
        expected = "、".join(str(n) for n in nums) if nums else "（无题目）"
        print(
            f"  - 第 {section['index']} 节“{section['title']}”："
            f"顶层题 {section['top_level_problems']}，预期 PDF 编号 {expected}。"
        )
    if report["source_map"]:
        print(f"源题号映射：已登记 {len(report['source_map'])} 个顶层题目。")

    if errors:
        print(f"\n错误（{len(errors)}）：")
        for item in errors:
            print(f"  - {item}")
    if warnings:
        print(f"\n提示（{len(warnings)}）：")
        for item in warnings:
            print(f"  - {item}")
    if errors:
        print(
            "\n结论：结构校验未通过。先修复上述错误，再编译并运行 check_layout.py。"
        )
        return 1
    print("\n结论：结构校验通过。继续编译、运行 check_layout.py 并查看页面。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
