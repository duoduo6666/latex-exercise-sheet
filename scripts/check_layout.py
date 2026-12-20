#!/usr/bin/env python3
"""检查 latex-exercise-sheet 生成的 PDF 版式、编译日志、书签和编号。

主要检查：
  1. 每个 \\exercisesection 标题是否和后续内容同页（防止标题孤行）；
  2. 每页正文下方是否有过大的空白（默认非末页 > 5cm、末页 > 8cm 告警）；
  3. .log 中是否有 TeX 错误（兼容 -file-line-error 输出）、Overfull box、缺字；
  4. PDF 书签数量是否与 \\exercisesection 数量一致（读取同名 .out）；
  5. 每个小节的顶层题号是否从 1 开始并连续（读取模板写出的 .exaudit）。

页底空白用 pdftoppm 生成的灰度 PGM 直接分析，不需要 Pillow；
脚本只需要 Python 标准库和 TeX Live 自带的 pdfinfo、pdftotext、pdftoppm。
还必须与同名 .tex、.log、.out、.exaudit 一起检查（均可用参数另行指定）。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

try:
    from validate_sheet import (
        numbering_buckets,
        parse_sheet,
        read_braced,
        skip_ws,
    )
except ImportError as exc:  # pragma: no cover - 仅在脚本被单独拿走时发生
    raise SystemExit(
        "check_layout.py 需要同目录下的 validate_sheet.py；请保持技能脚本目录完整。"
        f"（{exc}）"
    )


def reconfigure_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"找不到 {name}。请先安装 TeX Live（含 poppler 工具），或把 TeX Live 的 bin 目录加入 PATH。"
        )
    return path


def run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            "命令执行失败：\n  " + " ".join(cmd) + "\n" + (proc.stderr or proc.stdout)[-2000:]
        )
    return proc


def normalise(text: str) -> str:
    return re.sub(r"\s+", "", text)


FALLBACK_HEADING = re.compile(
    r"^\s*(?:习题|总\s*习题|进阶\s*习题)\s*\d+(?:\s*[-–—]\s*\d+)?\s*$"
)


def is_page_number(line: str) -> bool:
    return bool(re.fullmatch(r"\d+", line.strip()))


def logos_heading(line: str, titles: set[str]) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if normalise(stripped) in titles:
        return True
    return bool(FALLBACK_HEADING.match(stripped))


def find_orphan_headings(
    page_texts: list[str], titles: list[str]
) -> list[dict[str, object]]:
    wanted = {normalise(t) for t in titles if t.strip()}
    orphans: list[dict[str, object]] = []
    for page_no, text in enumerate(page_texts, 1):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for i, line in enumerate(lines):
            if not logos_heading(line, wanted):
                continue
            body_after = [x for x in lines[i + 1 :] if not is_page_number(x)]
            if not body_after:
                orphans.append({"page": page_no, "heading": line.strip()})
    return orphans


# 使用 -file-line-error 时，TeX 错误输出为 `./file.tex:12: ...`，
# 而不是以 `!` 开头。TeX 还会在约 79 列处折行，因此需要先合并
# “path:line: + 下一行错误消息”这种被折断的错误记录。
FILE_LINE_ERROR = re.compile(r"^.*?:\d+:\s+\S")
FILE_LINE_PREFIX = re.compile(r"^.*?:\d+:\s*$")
STANDALONE_ERROR_RE = re.compile(
    r"^(?:"
    r"!|LaTeX Error:|Package .*? Error:|Class .*? Error:|"
    r"Undefined control sequence\.|Missing \$ inserted\.|"
    r"Extra \}, or forgotten \$\.|Runaway argument\?|Emergency stop\.|"
    r"File ended while scanning|Paragraph ended before|"
    r"TeX capacity exceeded|I can't find file|"
    r"Missing number, treated as zero\.|Illegal unit of measure|"
    r"Double superscript\.|Double subscript\.|"
    r"Misplaced alignment tab character|Extra alignment tab has been changed|"
    r"Incomplete \\iffalse"
    r")"
)


def logical_log_lines(text: str) -> list[str]:
    """合并 -file-line-error 在 path:line: 后被折到下一行的错误消息。"""
    lines = text.splitlines()
    result: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if FILE_LINE_PREFIX.match(stripped) and i + 1 < len(lines):
            next_line = lines[i + 1].strip()
            if next_line and not FILE_LINE_PREFIX.match(next_line):
                result.append(stripped + " " + next_line)
                i += 2
                continue
        result.append(stripped)
        i += 1
    return result


def parse_log(log_path: Path) -> dict[str, object]:
    if not log_path.exists():
        return {
            "exists": False,
            "errors": [],
            "overfull": [],
            "missing_chars": [],
            "underfull": 0,
        }
    text = log_path.read_text(encoding="utf-8", errors="replace")
    errors: list[str] = []
    overfull: list[str] = []
    missing: list[str] = []
    underfull = 0
    for s in logical_log_lines(text):
        if s.startswith("!"):
            errors.append(s[:180])
        elif (
            FILE_LINE_ERROR.match(s)
            and "Warning:" not in s
            and not s.startswith(("Overfull", "Underfull"))
        ):
            errors.append(s[:180])
        elif s.startswith("Overfull"):
            overfull.append(s[:180])
        elif "Missing character:" in s:
            missing.append(s[:180])
        elif s.startswith("Underfull"):
            underfull += 1
        elif STANDALONE_ERROR_RE.match(s):
            errors.append(s[:180])
    # 去重并限制输出长度
    return {
        "exists": True,
        "errors": list(dict.fromkeys(errors))[:8],
        "overfull": list(dict.fromkeys(overfull))[:8],
        "missing_chars": list(dict.fromkeys(missing))[:8],
        "underfull": underfull,
    }


def read_pgm(path: Path) -> tuple[int, int, bytes]:
    """读取 pdftoppm -gray 生成的二进制 PGM（P5, maxval=255）。"""
    data = path.read_bytes()
    if len(data) < 2 or data[:2] != b"P5":
        raise RuntimeError(f"不是 P5 PGM 文件：{path}")
    pos = 2
    tokens: list[bytes] = []
    while len(tokens) < 3:
        while pos < len(data):
            byte = data[pos]
            if byte in b" \t\r\n":
                pos += 1
            elif byte == ord("#"):
                newline = data.find(b"\n", pos)
                pos = len(data) if newline == -1 else newline + 1
            else:
                break
        if pos >= len(data):
            raise RuntimeError(f"PGM 头部不完整：{path}")
        start = pos
        while pos < len(data) and data[pos] not in b" \t\r\n":
            pos += 1
        tokens.append(data[start:pos])
    try:
        width, height, maxval = (int(token) for token in tokens)
    except ValueError as exc:
        raise RuntimeError(f"PGM 头部无法解析：{path}") from exc
    if maxval != 255:
        raise RuntimeError(f"PGM 位深不是 8 位（maxval={maxval}）：{path}")
    # 头部最后一个字段后必须恰好跟一个空白；随后立即是像素数据。
    if pos < len(data):
        if data[pos : pos + 2] == b"\r\n":
            pos += 2
        elif data[pos : pos + 1] in (b" ", b"\t", b"\r", b"\n"):
            pos += 1
    needed = width * height
    pixels = data[pos : pos + needed]
    if len(pixels) < needed:
        raise RuntimeError(f"PGM 像素数据不足：{path}")
    return width, height, pixels


def find_last_ink_row(
    pixels: bytes, width: int, height: int, x0: int, x1: int, cutoff: int
) -> int | None:
    x0 = max(0, min(width, x0))
    x1 = max(x0, min(width, x1))
    if x1 <= x0:
        return None
    last: int | None = None
    for y in range(max(0, min(cutoff, height))):
        row = pixels[y * width + x0 : y * width + x1]
        if row and min(row) < 235:
            last = y
    return last


def check_gaps(
    pdf_path: Path,
    pages: int,
    page_width_cm: float,
    page_height_cm: float,
    args: argparse.Namespace,
    workdir: Path,
) -> tuple[list[dict[str, float]], list[dict[str, float]]]:
    pdftoppm = require_tool("pdftoppm")
    run(
        [
            pdftoppm,
            "-gray",
            "-r",
            str(args.dpi),
            str(pdf_path),
            str(workdir / "page"),
        ]
    )
    files = sorted(
        workdir.glob("page-*.pgm"),
        key=lambda p: int(re.search(r"-(\d+)\.pgm$", p.name).group(1)),
    )
    if len(files) != pages:
        raise RuntimeError(f"页数不一致：pdfinfo={pages}, pdftoppm={len(files)}")

    gaps: list[dict[str, float]] = []
    for page_no, image_path in enumerate(files, 1):
        width, height, pixels = read_pgm(image_path)
        # 允许最后一行/分割线伸入版心下沿约 max_depth_cm，但不要碰到页脚页码。
        cutoff_cm = page_height_cm - args.bottom_margin_cm + args.max_depth_cm
        cutoff = int(round(cutoff_cm / page_height_cm * height))
        x0 = int(round(args.left_margin_cm / page_width_cm * width))
        x1 = int(round(width - args.right_margin_cm / page_width_cm * width))
        last = find_last_ink_row(pixels, width, height, x0, x1, cutoff)
        gap_cm = max(
            0.0, cutoff_cm - ((last if last is not None else 0) / height * page_height_cm)
        )
        gaps.append({"page": page_no, "gap_cm": round(gap_cm, 1)})

    normal = [g for g in gaps if g["page"] != pages and g["gap_cm"] > args.max_gap_cm]
    final = [g for g in gaps if g["page"] == pages and g["gap_cm"] > args.max_final_gap_cm]
    return normal, final


def decode_bookmark_title(raw: str) -> str:
    """hyperref 的 .out 会把非 ASCII 标题写成八进制 UTF-16BE 字节。"""
    if not re.search(r"\\[0-7]{3}", raw):
        return raw

    data = bytearray()
    i = 0
    while i < len(raw):
        if (
            raw[i] == "\\"
            and i + 3 < len(raw)
            and all(ch in "01234567" for ch in raw[i + 1 : i + 4])
        ):
            data.append(int(raw[i + 1 : i + 4], 8))
            i += 4
        else:
            data.extend(raw[i].encode("utf-8", errors="replace"))
            i += 1
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", errors="replace")
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def parse_out_bookmarks(out_path: Path) -> list[tuple[int, str]]:
    text = out_path.read_text(encoding="utf-8", errors="replace")
    bookmarks: list[tuple[int, str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("\\BOOKMARK"):
            continue
        open_bracket = stripped.find("[")
        close_bracket = stripped.find("]", open_bracket + 1) if open_bracket >= 0 else -1
        if open_bracket < 0 or close_bracket < 0:
            continue
        try:
            level = int(stripped[open_bracket + 1 : close_bracket].strip())
        except ValueError:
            continue
        pos = close_bracket + 1
        # 跳过可选的 [] / [-] 参数
        while True:
            pos = skip_ws(stripped, pos)
            if pos < len(stripped) and stripped[pos] == "[":
                close = stripped.find("]", pos + 1)
                if close < 0:
                    break
                pos = close + 1
            else:
                break
        pos = skip_ws(stripped, pos)
        key = read_braced(stripped, pos)
        if key is None:
            continue
        _, pos = key
        pos = skip_ws(stripped, pos)
        title = read_braced(stripped, pos)
        if title is None:
            continue
        raw_title, _ = title
        bookmarks.append((level, decode_bookmark_title(raw_title)))
    return bookmarks


def check_bookmarks(
    pdf_path: Path, titles: list[str], out_path: Path
) -> tuple[dict[str, object], list[str]]:
    expected = len(titles)
    errors: list[str] = []
    result: dict[str, object] = {
        "out": str(out_path),
        "exists": out_path.exists(),
        "expected_sections": expected,
        "bookmarks": [],
        "ok": True,
    }
    if expected == 0:
        return result, errors
    if not out_path.exists():
        message = (
            f"缺少书签文件 {out_path.name}，无法确认 PDF 书签；"
            "请用 XeLaTeX 完整编译两遍（不要删除 .out 后再检查）。"
        )
        result["ok"] = False
        errors.append(message)
        return result, errors
    bookmarks = parse_out_bookmarks(out_path)
    result["bookmarks"] = [
        {"level": level, "title": title} for level, title in bookmarks
    ]
    level1 = [title for level, title in bookmarks if level == 1]
    result["level1_count"] = len(level1)
    if len(level1) != expected:
        result["ok"] = False
        errors.append(
            f"PDF 一级书签数量为 {len(level1)}，与 \\exercisesection 数量 {expected} 不一致。"
        )
        return result, errors
    # 标题只做提示性核对：含 LaTeX 命令的标题在 PDF 字符串中可能被 hyperref 改写。
    mismatched = []
    for index, (raw_title, bookmark_title) in enumerate(zip(titles, level1), 1):
        if normalise(raw_title) != normalise(bookmark_title):
            mismatched.append(
                {"index": index, "section": raw_title, "bookmark": bookmark_title}
            )
    result["title_mismatches"] = mismatched
    return result, errors


def read_numbering_audit(
    audit_path: Path,
) -> tuple[dict[str, list[int]], list[str]]:
    """读取模板写出的 .exaudit：SECTION 分节，PROBLEM|n 记录顶层题号。"""
    errors: list[str] = []
    leading: list[int] = []
    sections: list[list[int]] = []
    current = leading
    for line_no, raw in enumerate(
        audit_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
    ):
        line = raw.strip()
        if not line:
            continue
        if line == "SECTION":
            current = []
            sections.append(current)
            continue
        if line.startswith("PROBLEM|"):
            value = line.split("|", 1)[1].strip()
            try:
                current.append(int(value))
            except ValueError:
                errors.append(
                    f"编号审计文件第 {line_no} 行无法解析题号：{line[:80]}"
                )
            continue
        errors.append(f"编号审计文件第 {line_no} 行无法识别：{line[:80]}")
    return {"leading": leading, "sections": sections}, errors


def check_numbering(
    audit_path: Path, buckets: list[dict[str, object]]
) -> tuple[list[dict[str, object]], list[str]]:
    """用模板编译时写出的 .exaudit 验证每个小节的顶层题号。"""
    errors: list[str] = []
    records: list[dict[str, object]] = []
    if not buckets:
        return records, errors
    if not audit_path.exists():
        return [], [
            f"缺少编号审计文件 {audit_path.name}，无法验证编号重置；"
            "请基于当前模板用 XeLaTeX 完整编译两遍（不要删除 .exaudit 后再检查）。"
        ]

    parsed, audit_errors = read_numbering_audit(audit_path)
    errors.extend(audit_errors)
    actual_leading = parsed.get("leading", [])
    actual_sections = parsed.get("sections", [])

    expected_leading: list[int] = []
    expected_sections: list[tuple[str, list[int]]] = []
    for bucket in buckets:
        numbers = [int(n) for n in bucket.get("numbers", [])]
        if bucket.get("title") is None:
            expected_leading = numbers
        else:
            expected_sections.append((str(bucket.get("title")), numbers))

    if expected_leading or actual_leading:
        ok = actual_leading == expected_leading
        records.append(
            {
                "title": None,
                "expected": expected_leading,
                "actual": actual_leading,
                "ok": ok,
            }
        )
        if not ok:
            errors.append(
                "首个 \\exercisesection 之前的题目："
                f"审计文件记录顶层题号 {actual_leading or '（未找到）'}，"
                f"预期 {expected_leading}。"
            )

    if len(actual_sections) != len(expected_sections):
        errors.append(
            f"编号审计文件记录到 {len(actual_sections)} 个小节，"
            f"源码有 {len(expected_sections)} 个小节；"
            "请确认没有手工修改 .exaudit，并使用当前模板重新编译两遍。"
        )

    for index, (title, expected) in enumerate(expected_sections):
        got = actual_sections[index] if index < len(actual_sections) else []
        ok = got == expected
        records.append(
            {
                "title": title,
                "expected": expected,
                "actual": got,
                "ok": ok,
            }
        )
        if ok:
            continue
        hint = ""
        if got and got[0] != 1:
            hint = "（第一题编号不是 1；可能未按节重置）"
        elif expected and len(got) != len(expected):
            hint = "（审计记录数量与源码顶层题数不同）"
        elif got:
            hint = "（题号顺序或连续性不正确）"
        errors.append(
            f"小节“{title}”：编号审计记录顶层题号 {got or '（未找到）'}，"
            f"预期 {expected}{hint}。"
        )

    for extra in actual_sections[len(expected_sections) :]:
        errors.append(f"编号审计文件多出一个小节记录（题号 {extra}）。")

    return records, errors


def run_checks(args: argparse.Namespace) -> int:
    pdf_path = args.pdf
    if not pdf_path.exists():
        print(f"找不到 PDF：{pdf_path}", file=sys.stderr)
        return 2

    tex_path: Path = args.tex if args.tex is not None else pdf_path.with_suffix(".tex")
    if not tex_path.exists():
        print(
            f"找不到源 .tex：{tex_path}。请提供 --tex，或确保同名 .tex 存在；"
            "check_layout.py 需要源码来核对标题、书签和编号，拒绝在缺少源码时给出通过结论。",
            file=sys.stderr,
        )
        return 2
    try:
        source = tex_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        print(
            f"无法按 UTF-8 读取 {tex_path}；请将文件保存为 UTF-8 后重试。",
            file=sys.stderr,
        )
        return 2
    parsed = parse_sheet(source)
    structure_errors = list(parsed.errors)
    titles = [section.title for section in parsed.sections]
    buckets = numbering_buckets(parsed)

    pdfinfo = require_tool("pdfinfo")
    pdftotext = require_tool("pdftotext")
    info = run([pdfinfo, str(pdf_path)]).stdout
    pages_match = re.search(r"^Pages:\s+(\d+)", info, re.M)
    size_match = re.search(r"^Page size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", info, re.M)
    if not pages_match or not size_match:
        print("无法从 pdfinfo 读取页数或页面尺寸。", file=sys.stderr)
        return 2
    pages = int(pages_match.group(1))
    width_cm = float(size_match.group(1)) / 72 * 2.54
    height_cm = float(size_match.group(2)) / 72 * 2.54

    page_texts = run([pdftotext, "-layout", str(pdf_path), "-"]).stdout.split("\f")[:pages]
    orphans = find_orphan_headings(page_texts, titles)

    log_path = args.log if args.log else pdf_path.with_suffix(".log")
    log_info = parse_log(log_path)
    log_errors: list[str] = []
    if not log_info.get("exists"):
        log_errors.append(
            f"缺少编译日志 {log_path.name}，无法确认没有 TeX 错误；"
            "请用 XeLaTeX 完整编译后再检查。"
        )

    # 在 PDF 所在目录（工作区）内建普通临时目录；不要用 tempfile 的 0700 目录，
    # 否则 Windows 沙箱下 pdftoppm 子进程可能无权写入。
    workdir = pdf_path.resolve().parent / f".latex-layout-check-{uuid.uuid4().hex[:8]}"
    workdir.mkdir(parents=False, exist_ok=False)
    try:
        too_big, too_big_final = check_gaps(
            pdf_path, pages, width_cm, height_cm, args, workdir
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    numbering: list[dict[str, object]] = []
    numbering_errors: list[str] = []
    audit_path = args.audit if args.audit else pdf_path.with_suffix(".exaudit")
    if buckets and not structure_errors:
        numbering, numbering_errors = check_numbering(audit_path, buckets)

    out_path = args.out if args.out else pdf_path.with_suffix(".out")
    bookmark_report, bookmark_errors = check_bookmarks(pdf_path, titles, out_path)

    blocking = bool(
        orphans
        or log_info["errors"]
        or log_info["overfull"]
        or log_info["missing_chars"]
        or structure_errors
        or numbering_errors
        or bookmark_errors
        or log_errors
    )
    gaps_present = bool(too_big or too_big_final)
    issues = blocking or (args.strict_gaps and gaps_present)
    report = {
        "pdf": str(pdf_path),
        "tex": str(tex_path),
        "audit": str(audit_path),
        "pages": pages,
        "max_gap_cm": max((g["gap_cm"] for g in too_big + too_big_final), default=0),
        "large_gaps": too_big,
        "large_final_gaps": too_big_final,
        "gap_warnings": gaps_present,
        "gap_warnings_are_errors": args.strict_gaps,
        "orphan_headings": orphans,
        "structure_errors": structure_errors,
        "numbering": numbering,
        "numbering_ok": not numbering_errors,
        "numbering_errors": numbering_errors,
        "bookmarks": bookmark_report,
        "bookmark_errors": bookmark_errors,
        "log_errors": log_errors,
        "log": log_info,
        "ok": not issues,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if not issues else 1

    print(f"PDF：{pdf_path}")
    print(f"页数：{pages}")
    if too_big:
        print(f"非末页页底空白 > {args.max_gap_cm:g} cm：")
        for g in too_big:
            print(f"  - 第 {g['page']} 页：约 {g['gap_cm']:g} cm")
    else:
        print(f"非末页页底空白：正常（阈值 {args.max_gap_cm:g} cm）")
    if too_big_final:
        print(f"末页页底空白 > {args.max_final_gap_cm:g} cm：")
        for g in too_big_final:
            print(f"  - 第 {g['page']} 页：约 {g['gap_cm']:g} cm")
    if orphans:
        print("小标题与后续内容分离：")
        for item in orphans:
            print(f"  - 第 {item['page']} 页：{item['heading']}")
    else:
        print("小标题与后续内容分离：无")

    if structure_errors:
        print("源码结构解析错误（先运行 validate_sheet.py 修复）：")
        for item in structure_errors:
            print(f"  - {item}")
    elif buckets:
        if numbering_errors:
            print("小节编号与重置：")
            for item in numbering_errors:
                print(f"  - {item}")
        elif titles:
            print(
                f"小节编号与重置：正确（共 {len(buckets)} 组；"
                "每组顶层题号从 1 开始且连续）"
            )
        else:
            print(
                f"顶层题号：正确（从 1 开始且连续，共 "
                f"{len(buckets[0].get('numbers', []))} 题）"
            )

    if titles:
        if bookmark_errors:
            print("PDF 书签：")
            for item in bookmark_errors:
                print(f"  - {item}")
        elif bookmark_report.get("ok"):
            print(
                f"PDF 书签：正确（一级书签 {bookmark_report.get('level1_count', len(titles))} 个，"
                f"对应 {len(titles)} 个小节）"
            )
            mismatches = bookmark_report.get("title_mismatches") or []
            if mismatches:
                print("  提示：以下书签显示标题与原标题文本不同（请确认是 LaTeX 排版差异）：")
                for item in mismatches:
                    print(
                        f"  - 第 {item['index']} 节：源码“{item['section']}”"
                        f" → 书签“{item['bookmark']}”"
                    )
    else:
        print("PDF 书签：未找到 \\exercisesection，跳过书签验证（无分节时不需要书签）。")

    if log_info["errors"]:
        print("TeX 错误：")
        for item in log_info["errors"]:
            print(f"  - {item}")
    if log_errors:
        print("编译日志：")
        for item in log_errors:
            print(f"  - {item}")
    if log_info["overfull"]:
        print("Overfull box：")
        for item in log_info["overfull"]:
            print(f"  - {item}")
    if log_info["missing_chars"]:
        print("缺字：")
        for item in log_info["missing_chars"]:
            print(f"  - {item}")
    print(f"Underfull 告警数：{log_info['underfull']}")
    if blocking:
        conclusion = "存在需要处理的版式或输出问题。"
    elif args.strict_gaps and gaps_present:
        conclusion = "页底空白超过阈值（按 --strict-gaps）。"
    elif gaps_present:
        conclusion = "版式检查通过；页底空白仅为提示，不要通过减少作答空间来处理。"
    else:
        conclusion = "版式检查通过。"
    print("结论：" + conclusion)
    return 0 if not issues else 1


def main() -> int:
    reconfigure_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="要检查的 PDF")
    parser.add_argument(
        "--tex",
        type=Path,
        default=None,
        help="源 .tex（默认自动查找同名 .tex；缺少时拒绝通过）",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=None,
        help="XeLaTeX 日志（默认找同名 .log）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="hyperref 书签文件（默认找同名 .out）",
    )
    parser.add_argument(
        "--audit",
        type=Path,
        default=None,
        help="模板写出的编号审计文件（默认找同名 .exaudit）",
    )
    parser.add_argument(
        "--max-gap-cm", type=float, default=5.0, help="非末页页底空白告警阈值，默认 5cm"
    )
    parser.add_argument(
        "--max-final-gap-cm",
        type=float,
        default=8.0,
        help="末页页底空白告警阈值，默认 8cm",
    )
    parser.add_argument(
        "--bottom-margin-cm",
        type=float,
        default=2.0,
        help="模板下边距，默认 2cm",
    )
    parser.add_argument(
        "--left-margin-cm",
        type=float,
        default=2.2,
        help="模板左边距，默认 2.2cm",
    )
    parser.add_argument(
        "--right-margin-cm",
        type=float,
        default=2.2,
        help="模板右边距，默认 2.2cm",
    )
    parser.add_argument(
        "--max-depth-cm",
        type=float,
        default=0.4,
        help="版心下沿允许的深度，默认 0.4cm",
    )
    parser.add_argument(
        "--dpi", type=int, default=72, help="渲染分辨率，默认 72"
    )
    parser.add_argument(
        "--strict-gaps",
        action="store_true",
        help="把页底空白提示也作为失败条件（默认只提示，因为技能优先保留作答空间）",
    )
    parser.add_argument(
        "--json", action="store_true", help="输出机器可读 JSON"
    )
    args = parser.parse_args()
    try:
        return run_checks(args)
    except RuntimeError as exc:
        print(f"检查无法完成：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
