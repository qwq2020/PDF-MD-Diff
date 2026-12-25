# MinerU 精准解析 API 摘要（脚本已封装）

来源：https://mineru.net/apiManage/docs （2026-12 核对）

- 鉴权：请求头 `Authorization: Bearer <Token>`；Token 读环境变量 `MINERU`。
- 基地址：`https://mineru.net/api/v4`
- 限制：精准解析单文件 ≤ 200 MB、≤ 200 页（官方 readme 另写 ≤ 600 页，脚本按 200 页分片留余量）；每账号每天 1000 页优先额度。
- 本地文件批量上传：`POST /file-urls/batch`
  - body 示例：`{"files":[{"name":"book_001.pdf","is_ocr":true,"data_id":"pdfbook2md-001"}],"model_version":"vlm","language":"ch","enable_table":true,"enable_formula":true}`
  - 返回 `data.batch_id`、`data.file_urls`；对每个链接 `PUT <url>` 上传文件字节（**不要设 Content-Type**），上传完成后系统自动提交解析任务。
  - 单次申请 ≤ 50 个链接；`model_version`：`pipeline`（默认）/ `vlm`（推荐，中文质量更好）。
- 查询批量结果：`GET /extract-results/batch/{batch_id}`
  - `data.extract_result[]` 每项含 `data_id`、`file_name`、`state`（`pending`/`running`/`converting`/`done`/`failed`）、`err_msg`、`full_zip_url`、`extract_progress`。
- 结果 zip：`full.zip` 内含 `full.md`、`layout.json`（中间版式，`pdf_info[].para_blocks[].lines[].spans[]`）、`*_content_list.json`、`*_content_list_v2.json`、`*_model.json`、`images/`。
- 跨页段落标记：`layout.json` 中某些 span 带 `cross_page: true`，该 span 的文字属于**下一页**开头，被 MinerU 合并进上一页的段落块；`build_book.py` 在它前面插下一页的物理页锚点。
- 常用错误码：`A0202/A0211` Token 错误或过期；`-60006` 页数超限；`-60018` 当日额度用尽；`-60009` 队列已满。