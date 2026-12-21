# latex-exercise-sheet

一个用于 **DeepSeek Harness（DSH）** 的 LaTeX 习题纸生成技能：把文字、图片或文档整理成统一版式的 `.tex`，默认用 XeLaTeX 编译为 PDF，并通过源码校验与版式校验保证交付质量。

> 面向使用者的快速说明见本文件；面向 Agent 的详细操作规范见 [SKILL.md](./SKILL.md)。

## 特性

- **统一模板**：固定 A4、字号、页边距、标题、分隔线和题目块样式。
- **可选副标题**：`\exerciseheader[副标题]{主标题}` 在标题下方排一行副标题；省略方括号则只有主标题。
- **作答空间优先**：每个题目块预留独立作答区，宁可增加页数也不压缩留白。
- **多小问独立分块**：`problemgroup` + `subproblem` 让每个小问单独留白、可自然换页。
- **每节自动重新编号**：新的 `\exercisesection` 会把大题编号重置为 1。
- **PDF 书签**：每个 `\exercisesection` 自动生成一级 PDF 书签。
- **标题跟随第一题**：小节标题与第一道题在同一个不可分页块中。
- **源题号可追溯**：每个顶层题目通过 `% 原题：<源题号>` 固定映射，并核对三项统计。
- **自动校验**：源码结构/模板/图片/浮动体/留白检查 + 编译日志/版式/书签/编号检查。
- **零 Python 第三方依赖**：两个校验脚本只使用 Python 标准库，不需要 Pillow。

## 文件结构

```text
latex-exercise-sheet/
├── SKILL.md                    # Agent 操作手册与硬性要求
├── README.md                   # 本文件
├── .gitignore
├── references/
│   └── template.tex            # 唯一版式模板（版本 2.2.0）
└── scripts/
    ├── validate_sheet.py       # 编译前源码规范化校验
    └── check_layout.py         # 编译后 PDF / 日志 / 书签 / 编号校验
```

## 环境要求

- **TeX Live**（含 `xelatex`、`pdfinfo`、`pdftotext`、`pdftoppm`）
  - 模板依赖 `ctexart`、`geometry`、`amsmath`、`amssymb`、`graphicx`、`xcolor`、`enumitem`、`hyperref`。
- **Python 3.10+**（仅标准库）
  - 若系统 `python` 不可用，可改用 DSH 运行时 Python 或其他 Python 3.10+ 解释器。

## 快速开始

技能已位于工作区 `.dsh/skills/latex-exercise-sheet/`，DSH 会自动发现。也可以手动在工作目录中执行下面的流程（`$skill` 指向本目录）：

```powershell
$skill = "<path-to>/latex-exercise-sheet"
$py = "python"

# 1. 编译前源码校验
& $py "$skill/scripts/validate_sheet.py" "习题.tex"
if ($LASTEXITCODE -ne 0) { throw "validate_sheet.py 未通过" }

# 2. XeLaTeX 编译两遍（每遍都必须检查退出码）
$env:max_print_line = "10000"
foreach ($pass in 1..2) {
  xelatex -interaction=nonstopmode -halt-on-error -file-line-error "习题.tex"
  if ($LASTEXITCODE -ne 0) { throw "XeLaTeX 第 $pass 遍失败（exit $LASTEXITCODE）" }
}

# 3. 编译后版式、日志、书签和编号校验
& $py "$skill/scripts/check_layout.py" "习题.pdf" --tex "习题.tex" --log "习题.log"
if ($LASTEXITCODE -ne 0) { throw "check_layout.py 未通过" }

# 4. 渲染页面用于目视检查
New-Item -ItemType Directory -Force preview | Out-Null
pdftoppm -png -r 96 "习题.pdf" "preview/page"
```

两个脚本都支持 `--json` 输出机器可读结果，也都支持 `--help` 查看全部参数。

## 编写一份习题纸

从 [references/template.tex](./references/template.tex) 复制出目标 `.tex`，保留顶部版本标记：

```latex
% latex-exercise-sheet-template: 2.2.0
```

在 `\begin{document}` 后修改唯一的 `\exerciseheader{...}`，并按题意组织题目。需要副标题时把副标题写在方括号中，例如：

```latex
\exerciseheader[2025--2026 学年第二学期\quad 线性代数（A 卷）]{天津职业技术师范大学试卷}
```

不需要副标题时直接写 `\exerciseheader{主标题}`。随后按题意组织题目：

```latex
\exercisesection{习题 7-2}

% 原题：7-2-1
\begin{problemgroup}{求下列微分方程的通解。}
  \begin{subproblem}{5cm}
    $xy'-y\ln y=0$；
  \end{subproblem}
  \begin{subproblem}{5cm}
    $3x^2+5x-5y'=0$；
  \end{subproblem}
\end{problemgroup}

% 原题：7-2-2
\begin{problem}{6cm}
求微分方程 $y'=2xy$ 满足 $y(0)=1$ 的特解。
\end{problem}
```

### 必须遵守的约定

- **单题**用 `problem`；**多小问**必须用 `problemgroup` + 多个 `subproblem`，不要使用旧的 `subquestions`。
- 每个顶层 `problem` 或 `problemgroup` 前写一行 `% 原题：<源题号>`，全文件唯一；`problemgroup` 只在组前写一次，小问自动对应 `(1)(2)...`。
- 文件末尾写三项统计，必须与源码实际数量一致：

  ```latex
  % 原题总数：37；小问块总数：92；作答块总数：111
  ```

  - 原题总数 = 顶层 `problem` 数 + `problemgroup` 数
  - 小问块总数 = `subproblem` 数
  - 作答块总数 = `problem` 数 + `subproblem` 数

- **不要改导言区**：`validate_sheet.py` 会把导言区与当前 `references/template.tex` 逐字比对。仅允许：
  - 按需删除 `\exerciseheader` 中的姓名/日期行；
  - 额外宏包单独成行最小添加，并在文件头注释说明用途。
- **块内禁止浮动体**：不要使用 `figure`、`table`、`algorithm` 等浮动环境。图片用 `center` + `\includegraphics`，表格用非浮动 `tabular`/`tabularx`；需要图注时加载 `caption` 并用 `\captionof`。
- **注释必须单独成行**：正文里的 `%` 必须转义为 `\%`；行内注释会被直接判错，避免 `50%` 这类内容被 LaTeX 当作注释静默截断。
- **作答留白**：每个块使用 `{高度}` 参数，建议 2.5–12 cm；校验器默认拒绝低于 2.5 cm 或高于 18 cm 的单块留白，超过 12 cm 会给出提示。
- **待确认内容**：在源码中用单独一行的 `% 待确认：...` 标记，并在交付说明中列出；不要用 `TODO`、`TBD`、`待补充` 等占位符，它们会被判错。
- 原题没有分节标题时不要强行加 `\exercisesection`：此时题号连续，PDF 也不会生成小节书签。

## 校验脚本说明

### `validate_sheet.py`（编译前）

检查源码级规范：

- 模板版本、导言区与 `template.tex` 一致性；
- `problem` / `problemgroup` / `subproblem` 结构与嵌套；
- 不允许旧 `subquestions`、嵌套 `subproblem`、把 `1(1)`/`1(2)` 拆成多个顶层题；
- 源题号映射完整性、唯一性；
- 三项统计与实际数量一致；
- 图片文件存在、浮动体是否出现在题目块内；
- 单块留白区间、正文行内注释、占位符、模板示例残留；
- 标题、小节和手动分页约束。

常用参数：

```text
--min-space-cm 2.5        # 单块留白下限
--max-space-cm 18         # 单块留白硬上限
--allow-missing-source-map  # 仅用于迁移旧文件
--allow-missing-summary     # 仅用于迁移旧文件
--json                    # 输出 JSON
```

### `check_layout.py`（编译后）

检查编译产物：

- TeX 错误（兼容 `! ...` 与 `-file-line-error`，包括日志折行）；
- Overfull box、缺字、Underfull 告警统计；
- 标题孤行、页底空白（非末页 > 5 cm、末页 > 8 cm 仅提示；`--strict-gaps` 才阻断）；
- PDF 一级书签数量与 `\exercisesection` 是否一致；
- 每个小节的顶层题号是否从 1 开始并连续（读取 `.exaudit`）；
- 依赖的同名 `.tex`、`.log`、`.out`、`.exaudit` 是否齐全。

无分节时不需要 `.out`；有分节时缺少 `.out` 会阻止通过。缺少源 `.tex` 时脚本会拒绝给出通过结论。

常用参数：

```text
--tex FILE      # 源 .tex（默认查找同名 .tex）
--log FILE      # 编译日志（默认同名 .log）
--out FILE      # hyperref 书签文件（默认同名 .out）
--audit FILE    # 编号审计文件（默认同名 .exaudit）
--strict-gaps   # 将页底空白提示升级为失败条件
--json          # 输出 JSON
```

## 编译产物

每次完整编译会在 `.tex` 旁生成：

- `习题.pdf`：交付文件；
- `习题.log`：TeX 日志，`check_layout.py` 用来检查错误、Overfull 和缺字；
- `习题.out`：hyperref 书签信息；
- `习题.exaudit`：模板写出的编号审计文件（`SECTION` / `PROBLEM|n`）；
- 其他辅助文件（`.aux` 等）。

校验前不要删除 `.log`、`.out`、`.exaudit`；缺失后重新编译两遍即可。`check_layout.py` 只读取 `.exaudit` 判断编号，因此正文里的枚举列表、长标题、公式标题不会造成题号误报。

## 维护模板

模板结构变化时，需要同步：

1. 修改 [references/template.tex](./references/template.tex) 顶部的版本标记；
2. 更新 [scripts/validate_sheet.py](./scripts/validate_sheet.py) 中的 `TEMPLATE_VERSION_FALLBACK` 及核心检查；
3. 在 [SKILL.md](./SKILL.md) 中更新模板版本说明；
4. 分别用带副标题、不带副标题的写法各生成一份样例，运行两道校验并查看页面。

当前模板版本：**2.2.0**。
