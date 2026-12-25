---
name: pdf-book2md
description: 把整本 PDF（含纯扫描件）转成与 Obsidian 插件 PDF-MD Diff 配套的 Markdown 书文件夹。自动检测 PDF 是否有文字层，没有则用 OCRmyPDF 生成文字层版本；调用 MinerU 精准解析 API（vlm 模型，超过 200 页自动分片续跑）把 PDF 转成结构化结果；严格按 references/anchors.md 约定输出新方案书文件夹：分章 Markdown、主用 书名.pdf、原始底稿 书名-原稿.pdf、attachments/book.json、attachments/笔记名/image-001 图片，原始数据打包归档在书文件夹外。当用户说「把这本书的 PDF 转成 Markdown / 导入 Obsidian / 给扫描版 PDF 加文字层并转 Markdown / 用 MinerU 转书并配上页码锚点」时使用。
---

# pdf-book2md：PDF → 与 PDF-MD Diff 配套的书文件夹

输出必须符合 [references/anchors.md](references/anchors.md)（本仓库唯一接口约定，插件与 Skill 同仓维护）。MinerU API 摘要见 [references/mineru_api.md](references/mineru_api.md)。

## 前提

- 环境变量 `MINERU` 已设置（MinerU 精准解析 API Token）。脚本也会回退读 Windows 注册表里的用户/系统环境变量；**绝不把 Token 写进任何文件**。
- 依赖用 `uv run` 临时装：`--with pymupdf --with requests --with ocrmypdf`。
- OCR 引擎：本机 Tesseract（Windows 可用 `winget install UB-Mannheim.TesseractOCR` 安装，脚本会自动找 `C:\Program Files\Tesseract-OCR`）；中文语言包在 `assets/tessdata/`（chi_sim、chi_tra、eng、osd 与 configs）。
- **输入的原件 PDF 只读**，任何脚本都不修改它。

## 最终成品结构（新方案）

```text
<书名>/
├─ 00-可跳转目录.md
├─ 01-标题.md、02-标题.md …
├─ <书名>.pdf              主用 PDF：有 OCR 文字层时是文字层版本，否则是原件
├─ <书名>-原稿.pdf          仅在有 OCR 文字层时：原始扫描件/底稿
├─ 读书笔记/                按需才有：有额外散文件或疑字清单/校注时才创建
│  ├─ <原目录的额外散文件>   如 _金句.md、_疑问.md（正文、PDF 以外的散文件）
│  ├─ <书名>_疑字清单.md    有未决疑字时（插件的判字面板与正文标记读它）
│  ├─ <书名>_AI校注.md      校注，与正文分开
│  └─ 疑字图/              疑字条目用的原页放大截图：C00012.png …
├─ <原目录已有的主题子目录>/  如 _名词解释/：先前就是子目录的，原样保留在书文件夹根目录
└─ attachments/
   ├─ book.json            书的配对与归档信息（第 2 版）
   └─ <笔记名>/            该篇笔记引用的图片：image-001.jpg、image-002.png …
```

- 书文件夹根目录只放书本身：书 PDF、可跳转目录与章节 Markdown，以及原有的 `attachments/`（保持现状不动）和原目录已有的主题子目录。
- `读书笔记/` 不预先自动创建：只有判定原目录（原 PDF 所在目录）内有正文和 PDF 以外的散文件时，才在书文件夹下创建 `读书笔记/` 并把这些散文件移入（不进插件正文目录，子目录可按内容主题扩展命名）；没有这类散文件就不建这个目录。
- 原目录中的子目录（如 `_名词解释/`）如果先前就是一个子目录，直接让它以子目录的形式保留在书文件夹根目录，不必再放入 `读书笔记/`。
- 疑字清单与 AI 校注固定叫 `<书名>_疑字清单.md`、`<书名>_AI校注.md`，放在 `读书笔记/` 下；疑字图放 `读书笔记/疑字图/`，不再用 `98-`/`99-` 前缀。

- `<笔记名>` = 同书目 Markdown 文件名去掉 `.md`；没有图片的笔记不建空目录。
- 图片按正文出现顺序编号 `image-001`、`image-002`…，保留原扩展名；Markdown 内用相对路径引用 `attachments/<笔记名>/image-001.jpg`。
- 成品书文件夹只保留上面这些内容；MinerU 原料、过程报告等原始数据默认打包到书文件夹外面的 `_归档/<书名>-转换原始数据.zip`。疑字清单由 `scripts/doubts.py` 生成/更新（写法见 anchors.md 第六节），脚本不动 `<书名>_AI校注.md`。

## 书籍卡 frontmatter

根目录的每个 Markdown（章节文件和 `00-可跳转目录.md`）都按外部书籍模板生成 frontmatter，字段与顺序以模板为准：

- 模板路径从本机 `.env.local` 的 `PDF_BOOK2MD_TEMPLATE` 读取，也可用 `--template <路径>` 指定；`.env.local` 已被 Git 忽略，只保存在本地。模板不存在、无法读取或无法解析时**立即报错停止**，明确提示用户决定，不做旧模板兜底。
- 字段取值：`title` 为书名（与 PDF 所在文件夹名、PDF 主文件名一致）；`pdf` 指向主用 PDF；`doc_type: book`；`doc_id` 为 `book-XXXX`，全程唯一——已有值保留，新文件从知识库已有最大编号 +1 开始分配，绝不重复；`created`/`updated` 已有值保留，否则用当前转换时间或文件时间。
- 元数据优先级：先读与 PDF 同目录、同名的 Markdown（如 `证券分析.pdf` 对应 `证券分析.md`），再读 PDF 原始元数据；仍缺失的字段由 AI 检索网络查证后写入 `--metadata-json`，查不到就留空并在报告里列出，**绝不编造**。元数据 JSON 支持 `author`、`publisher`、`published_date`、`edition`、`summary`、`tags` 以及按文件名索引的 `summaries`。
- `summary` 每篇 Markdown 写各自的摘要：已有值保留；可由 `--metadata-json` 的 `summaries` 提供；未提供时从该篇正文首段提取，不把同一本书的摘要复制到所有章节。
- `tags` 同一本书的所有 Markdown 保持一致，按知识库 `标签治理规则.md` 与 `标签词表.md` 生成：只写规范标签，别名自动归一；无匹配时留空并提示，不硬造标签。
- 校验：`check_book.py` 会按同一模板校验根目录所有 Markdown 的字段集合、顺序、`doc_id` 唯一性、`title`/`pdf`/`doc_type` 与 `tags`。

## 一条龙命令

```bash
uv run --with pymupdf --with requests --with ocrmypdf python <技能目录>/scripts/run_pipeline.py \
  --pdf "<原件.pdf>" --out "<成品书文件夹>"
```

依次完成：检测文字层 → 无文字层则 OCR 生成文字层版本（放在书文件夹外的工作目录）→ MinerU 解析（自动按每片 ≤200 页切分、上传、轮询、合并）→ 按约定整理书文件夹 → 自检 → 把 MinerU 原料、OCR 临时文件与过程报告打包归档 → 删除工作目录。

常用参数：

- `--no-ocr` 跳过 OCR；`--skip-mineru` 只用工作目录里已有的 MinerU 结果重新整理；
- `--chunk-pages 200`；`--start N --end M` 只跑一段页码试跑（自动跳过全量覆盖检查，且不归档、保留工作目录）；
- `--split auto|toc|titles|single`（默认 `auto`：优先识别原书目录页，不再用 PDF 书签）；`--title "书名"`；
- `--work-dir <目录>` 指定工作目录（默认 `<成品同级>/.pdf-book2md-work/<书名>/`）；
- `--archive-dir <目录>` 指定归档目录（默认 `<成品同级>/_归档/`）；
- `--no-archive` 成功后直接删除原始数据（不建议，重做要重新花 OCR 时间和 MinerU 额度）；`--keep-work` 保留工作目录；
- `--template <路径>` 指定书籍卡模板；`--metadata-json <JSON>` 传入查证后的元数据与逐篇摘要；`--vault <目录>` 指定分配 `doc_id` 时扫描的知识库根目录（默认读 `.env.local` 的 `PDF_BOOK2MD_VAULT`）；`--doc-id-start book-XXXX` 可显式指定起始编号。

步骤可单独运行（脚本同在 `scripts/`）：

1. `detect_text_layer.py <pdf> [--json]` —— 状态 `full` / `partial` / `none`。
2. `ocr_textlayer.py <pdf> [--out <OCR副本.pdf>] [--lang chi_sim+chi_tra] [--overwrite]` —— 已有文字层的页跳过，只 OCR 缺失页（`--force-ocr` 全部重做）；输出已存在则默认跳过，可断点续跑（未给 `--out` 时输出到原件旁的 `<原文件名>-OCR.pdf`）。
3. `mineru_convert.py <pdf> --out <工作目录>/MinerU [--start N --end M]` —— 分片提交 MinerU 精准解析（默认 `vlm` 模型、`ds_ocr=true`），结果存 `chunks/<编号>/raw/`，合并成 `merged_layout.json` + `images/`，进度记在 `manifest.json`，中断后重跑同一命令自动续上。
4. `build_book.py --pdf <原件.pdf> --mineru <工作目录>/MinerU --out <成品书文件夹> [--title 书名] [--text-layer-pdf <OCR 文字层 PDF>] [--report <报告.md>] [--split auto] [--template <模板>] [--metadata-json <JSON>] [--vault <库根>] [--doc-id-start book-XXXX]` —— 按模板整理成书文件夹；需要 OCR 文字层时显式传 `--text-layer-pdf`。
5. `check_book.py <成品书文件夹> [--allow-partial] [--template <模板>] [--vault <库根>]` —— 校验目录结构、锚点覆盖、模板 frontmatter、`doc_id` 唯一、`attachments/book.json`、图片链接与命名、脚注引用与定义配对；必须 PASS。
6. `sync_book.py <书文件夹> [--fix]` —— 手动增删、重命名章节或删掉部分页面后，检查并按实际 Markdown 重新同步 `attachments/book.json`（`files`、`pdfPages`、`printedPages`、`skippedPages` 等）；默认只检查，加 `--fix` 才写回，已有的 `conventions` 等扩展字段保留。可用 `uv run --with pymupdf python sync_book.py <书文件夹> --fix` 运行（有 pymupdf 才能从 PDF 读取最新总页数）。

## 整理规则（build_book.py 已实现，改动前先读 anchors.md）

- 拆章：识别原书目录页（不读 PDF 书签），以原目录页的文字结构为基准，最后用正文标题兜底；目录列出的条目生成章节文件，文件名 `01-标题.md`、`02-标题.md`。
- 原书目录页只用来生成 `00-可跳转目录.md`，不再单独输出成 Markdown。可跳转目录以原目录页为基准：「第X部分」只加粗分组，不用 Markdown 标题；目录列出的一级章节统一用 `#`，并把「第X章」和章名合并成一行；章节内部的小标题用 `##`/`###` 补在章下面。
- 封面、书名页、扉页、原书目录页、版权/出版信息页不转正文，登记到 `book.json.skippedPages`；序言、推荐序、致读者、导言、正文、附录保留。
- PDF 命名：有 OCR 文字层时，主用文件 `out/<书名>.pdf` 是文字层版本，原件另存 `out/<书名>-原稿.pdf`；没有文字层时主用就是原件副本，不另存 `-原稿`。frontmatter 指向主用文件。
- 每个根目录 Markdown（章节文件和 `00-可跳转目录.md`）的 frontmatter 都按外部模板字段与顺序生成，其中 `pdf: "[[<书名>.pdf]]"` 指向主用文件；`00-可跳转目录.md` 不列进 `book.json` 的 `files`。
- 每个转成正文的物理页一个 `<!--pdf-page.N-->`，紧跟印刷页 `<!--p.M-->`（无可靠印刷页的页不写 `p` 锚点）；空白页、插图页也写锚点并独占一段；`skippedPages` 里的页不写锚点。
- 段落跨页：MinerU `layout.json` 里 `cross_page: true` 的 span 属于下一页开头，锚点直接插在该 span 文字之前（段中接缝）。
- 一页跨两个文件：锚点在上一个文件里，下一个文件开头写同形式的「续页锚点」独占一段。
- 页首就是章标题时：物理页锚点独占一段放在标题前；印刷页锚点与标题分开，留在标题后。
- 脚注写法：正文原注号的位置换成 `[^n]`（紧贴被注释词句之后，替代 `(1)`、`〔1〕`、`①` 等原注号）；脚注内容集中放在所在章文件文末的 `---` 分隔线之后，写成 `[^n]: 注文`（冒号后空一格），**不写 `## 注释` 之类的注释标题**。编号看原书：每章各有一份脚注的每篇从 `[^1]` 起，全书脚注集中在全书最后的整本从 `[^1]` 起连续编号。
- 脚注的页码锚点：定义开头不写锚点；脚注文字跨页时只在跨页接缝处保留物理页锚点（如 `他<!--pdf-page.8-->们`），脚注区里独占一段的锚点照原样保留；脚注里的锚点与正文锚点一起计入物理页覆盖。`build_book.py` 负责按此整理，`check_book.py` 校验文末定义、编号连续、分隔线与注释标题，以及正文 `[^n]` 是否有对应定义（定义未被引用只给提示）。
- 图片：每篇笔记的图片复制到 `attachments/<笔记名>/image-001.ext` 并改写为相对链接；没有图片不建空目录。
- 印刷页偏移 `printedPageOffset` 取「物理页 − 印刷页」众数；未读到页码的页按邻近实测页偏移补齐并列入报告待核；与偏移不符的页码跳号也列待核。
- 标题规则：正文章一级标题统一 `#`，「第X章」与章名合并成一行（不按原书排版拆行）；正文小标题用 `##`/`###`；「第X部分」只加粗、不用 Markdown 标题。
- `attachments/book.json` 第 2 版字段：`version`、`id`（`lunzhu2md-` + 书名哈希 10 位）、`title`、`pdf`（主用 `<书名>.pdf`）、`originalPdf`（有 OCR 时为 `<书名>-原稿.pdf`，否则同 `pdf`）、`pageCount`、`printedPageOffset`、`writingMode: horizontal-tb`、`indexNote: 00-可跳转目录.md`、`files[{path, pdfPages, printedPages}]`、`skippedPages`（可选，不转正文的物理页范围）、`generator`。
- 用户手动改过书文件夹（删章、改名、删页）后，用 `sync_book.py <书文件夹> --fix` 同步 `book.json`；脚本只更新 `book.json`，不会改 Markdown 和 `00-可跳转目录.md`。若删改过章节文件，还要看看脚本提示的 `00-可跳转目录.md` 失效链接并手动更新目录链接。
- 过程报告默认写到书文件夹旁边的 `<书名>-转换报告.md`（`--report` 可改）；完成后把其中的**待核项**（推定页码、跳号、缺页、空白页、缺失图片）转述给用户。

## 注意

- 不要把输出写进用户已有的笔记文件上；目标文件夹已存在同名笔记时先询问用户。
- 成品移动、备份时要整个书文件夹一起搬（Markdown 里的图片是相对路径）。
- MinerU 每个账号每天 1000 页优先额度；一本 800 页的书当天基本占满额度。
- 精准解析单次 ≤200 页；脚本已自动分片，不要绕过脚本手工提交整本大书。
- 没有文字层且没 OCR 的 PDF 也能生成 Markdown，但之后插件只能按页跟随；需要逐行对齐就必须产出文字层主用 PDF。