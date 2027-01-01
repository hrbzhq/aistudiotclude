# Code Wiki · 商务智能体（私有化 AI 标书生成平台）

本文是**代码导航手册**：讲清楚每个文件干什么、关键函数在哪、模块之间怎么调用。
设计动机与取舍见 [架构设计](file:///workspace/docs/ARCHITECTURE.md)，部署运维见 [部署指南](file:///workspace/docs/DEPLOY.md)。

---

## 一、项目概览

| 属性 | 值 |
|------|-----|
| 定位 | 面向企业投标场景的**纯私有化** AI 标书生成系统 |
| 后端 | Python 3.10+ / FastAPI / SQLAlchemy 2.0 / SQLite |
| 模型接入 | 任意 OpenAI 兼容服务（vLLM / Ollama / Xinference / 自建网关） |
| 扫描件 | 逐页 OCR，PaddleOCR 本地识别 / 内网视觉模型，可插拔 |
| 前端 | 原生 JS 单页，无构建步骤 |
| 认证 | 账号密码 + 自实现 HS256 JWT，三种角色（admin / editor / viewer），标准库实现 |
| 主工作流 | 招标解析（含 OCR） → 目录规划 → 章节生成 → AI 改写 → 合规校验 → Word 导出 |

技术选型的第一原则是**零外部 SaaS 依赖**：不引入 Redis、向量数据库、消息队列，
全部状态落在 `backend/data/` 一个目录里，客户现场一条命令即可跑起来。

---

## 二、目录结构

```
/workspace
├── backend/app/
│   ├── main.py          FastAPI 入口（lifespan 建表、创建初始管理员、挂路由、托管前端）
│   ├── config.py        全部配置（pydantic-settings，环境变量覆盖）
│   ├── db.py            引擎、会话工厂、Base、init_db
│   ├── deps.py          认证依赖：JWT → 当前用户 → 角色判定
│   ├── models.py        ORM 模型（9 张表）
│   ├── schemas.py       Pydantic 出入参与抽取结果 Schema
│   ├── jobs.py          后台作业（独立 DB 会话）
│   ├── api/             HTTP 路由层（含 auth.py 登录与用户管理、template.py 导出模板、history.py 版本历史）
│   └── services/        领域服务层
│       ├── ocr/         扫描件识别（paddle / vlm 可插拔）
│       ├── auth.py      密码哈希 / JWT 签发解析 / 角色常量
│       ├── factcheck.py 事实核对：无出处的事实 → 遮罩成待补充
│       ├── factgraph.py 关联校验：主体与事实的对应关系是否成立
│       ├── arith.py     算术自洽：分项合计、单价×数量、大小写金额
│       ├── exporter.py  正文渲染
│       ├── export_plan.py 按招标特征决定哪些章节进导出件
│       ├── template.py  导出模板：内置生成、上传校验、两阶段渲染
│       └── history.py   章节版本历史与标书快照
├── backend/scripts/
│   ├── mock_llm.py      Mock 模型服务（无 GPU 也能联调，返回写死数据）
│   ├── sim_llm.py       模拟 gemma-4-26b-a4b-it（读输入文本后按该型号档位抽取，用于预演验收）
│   └── smoke_test.py    端到端冒烟测试
├── frontend/            单页界面
├── docs/                架构与部署文档
├── Dockerfile / docker-compose.yml
└── README.md
```

**分层约定**：`api/` 只做参数校验与编排，不写业务逻辑；业务逻辑全在 `services/`；
耗时任务统一放 `jobs.py` 用独立会话执行。

---

## 三、核心数据模型

[models.py](file:///workspace/backend/app/models.py) 共 9 张表，关系如下：

```
KnowledgeDoc ──1:N──> KnowledgeChunk
  (知识库文档)          (切片 + float32 向量)

Tender ──1:N──> BidProject ──1:N──> BidSection
(招标文件)        (标书项目)          (章节)
                      │                 │
                      │                 └──1:N──> SectionVersion（章节版本）
                      └──1:N──> ProjectSnapshot（整本快照）

User（账号与角色，独立表，与业务数据无外键）
```

| 模型 | 行号 | 关键字段 |
|------|------|----------|
| [KnowledgeDoc](file:///workspace/backend/app/models.py#L18-L39) | L18 | `category`（资质/业绩/合同/方案/模板）、`status`、`chunk_count` |
| [KnowledgeChunk](file:///workspace/backend/app/models.py#L41-L54) | L41 | `text`、`embedding`（归一化 float32 二进制）、`page` |
| [Tender](file:///workspace/backend/app/models.py#L56-L77) | L56 | `raw_text`、`extracted_json`（结构化抽取结果）、`parse_status` |
| [BidProject](file:///workspace/backend/app/models.py#L79-L96) | L79 | `tender_id`、`compliance_json`（最近一次校验报告）、`status` |
| [BidSection](file:///workspace/backend/app/models.py#L98-L115) | L98 | `level`、**`requirement_refs`**、`intent`、`content`、`status` |
| [ExportTemplate](file:///workspace/backend/app/models.py#L126-L138) | L126 | 企业导出模板，`unknown_vars` 记录扫描到的未定义变量 |
| [SectionVersion](file:///workspace/backend/app/models.py#L141-L161) | L141 | 章节版本：`version_no`、`content`、`source`、`instruction` |
| [ProjectSnapshot](file:///workspace/backend/app/models.py#L165-L184) | L165 | 整本标书快照：`payload`（章节 JSON）、`reason`、统计字段 |
| [User](file:///workspace/backend/app/models.py#L187-L204) | L187 | `username`（唯一索引）、`password_hash`、`role`、`is_active`、`must_change_password`、`last_login_at` |

### 关键设计：`requirement_refs`

见 [models.py#L110-L111](file:///workspace/backend/app/models.py#L110-L111)。这一列存逗号分隔的要求编号
（`S1` 星号项 / `Q1` 资质 / `P1` 评分项），是贯穿全系统的**连接键**：

- 目录规划时由模型填写 → [outline.py](file:///workspace/backend/app/services/outline.py)
- 章节生成时还原成要求原文注入 prompt → [_requirement_text()](file:///workspace/backend/app/services/generator.py#L161-L188)
- 合规校验时反查「哪些章节在响应这条要求」→ [_build_ref_map()](file:///workspace/backend/app/services/compliance.py#L149-L158)

---

## 四、服务层逐个说明

### 4.1 模型适配层 [llm.py](file:///workspace/backend/app/services/llm.py)

唯一与模型服务通信的模块，只依赖 OpenAI 兼容协议。换模型只改 `.env`。

| 函数 | 行号 | 职责 |
|------|------|------|
| [LLMError](file:///workspace/backend/app/services/llm.py#L24-L25) | L24 | 统一异常类型，上层全部按它捕获 |
| [chat()](file:///workspace/backend/app/services/llm.py#L39-L77) | L39 | `/chat/completions`，返回文本 |
| [_extract_json()](file:///workspace/backend/app/services/llm.py#L81-L123) | L81 | **从模型输出中稳健抠 JSON**：先试 ```` ```json ```` 包裹，再退化为括号配对扫描 |
| [chat_json()](file:///workspace/backend/app/services/llm.py#L126-L163) | L126 | 要求 JSON 输出，解析失败追加纠正提示重试 |
| [embed()](file:///workspace/backend/app/services/llm.py#L166-L192) | L166 | `/embeddings`，按 batch 分批 |
| [health()](file:///workspace/backend/app/services/llm.py#L195-L221) | L195 | 探测 chat + embed 是否都可用 |

`_extract_json` 是这里最值得注意的实现：模型经常在 JSON 前后夹解释文字、或用 Markdown 代码块包裹，
直接 `json.loads` 会大面积失败。括号配对扫描能处理嵌套与字符串内的括号。

### 4.2 文档解析 [parser.py](file:///workspace/backend/app/services/parser.py)

| 函数 | 行号 | 职责 |
|------|------|------|
| [ParsedDoc](file:///workspace/backend/app/services/parser.py#L27-L40) | L27 | 解析结果：`text`、`pages`、`ocr_pages`、`blank_pages`，以及 `warning` 属性 |
| [parse_document()](file:///workspace/backend/app/services/parser.py#L133-L147) | L133 | 按后缀分发 PDF / DOCX / TXT |
| [_parse_pdf()](file:///workspace/backend/app/services/parser.py#L201-L280) | L201 | **逐页判断文本密度**，扫描页渲染成 PNG 走 OCR；缺页记入 `blank_pages` |
| [_pdf_page_text()](file:///workspace/backend/app/services/parser.py#L149-L199) | L149 | **表格还原**：版面检测把表格区域换成 Markdown，其余文本按纵向位置合并 |
| [_parse_docx()](file:///workspace/backend/app/services/parser.py#L282-L317) | L282 | 按**文档流顺序**遍历段落与表格，表格转 Markdown（不再堆到文末） |
| [_table_to_markdown()](file:///workspace/backend/app/services/parser.py#L66-L86) | L66 | 二维单元格 → Markdown，PDF 与 DOCX 共用 |
| [_fuse_pages()](file:///workspace/backend/app/services/parser.py#L99-L131) | L99 | **跨页/跨节合并**：上一段未以句末标点结束时拼回同一句 |
| [_merge_split_tables()](file:///workspace/backend/app/services/parser.py#L120-L172) | L120 | **跨页表格接回**：被分页切开的表拼成一张，重复表头自动丢弃 |
| [split_text()](file:///workspace/backend/app/services/parser.py#L329-L363) | L329 | 按段落边界切片，带 overlap 保语义连贯 |
| [window_text()](file:///workspace/backend/app/services/parser.py#L365-L380) | L365 | 长招标文件分窗，尽量在换行处断开 |

`_parse_pdf` 是「混合形态」的关键：真实招标文件常是电子版正文夹扫描附件，
所以它按页判断而不是整份文档一刀切。判定阈值是 `OCR_MIN_CHARS_PER_PAGE`。

**两个曾让星号项凭空消失的坑，现在都在解析层解决**：

1. `page.get_text()` 把表格拍平成单列，表头、单元格、`★实质性` 各占一行，
   行列对应关系丢失 → 「技术参数表里标注★的条款」整类要求抽不出来。
   `_pdf_page_text` 用 `page.find_tables()` 把表格区域的文本块剔除，
   换回 Markdown，★ 与它所属的技术要求重新落在同一行。
2. 一句话被分页切断（条件在上一页、否决结论在下一页）时，
   单独看每一页都只是残句，模型会把结论句丢掉。`_fuse_pages` 在
   上一段未以 `。！？：|` 结束、且下一段不是章节标题/表格时直接拼接。

验收集上的实测效果：星号项召回 0.833 → 1.0，评分细则 0.667 → 1.0
（同一份内容，PDF 与 DOCX 不再有差别）。

### 4.3 扫描件识别 [ocr/](file:///workspace/backend/app/services/ocr)

可插拔 OCR 层，两种实现共用同一接口，业务代码感知不到差异。

| 文件 / 符号 | 职责 |
|-------------|------|
| [base.py](file:///workspace/backend/app/services/ocr/base.py) | `OCRProvider` 抽象基类（`available()` + `recognize()`）、`OCRError`、`OCRPageResult` |
| [paddle_provider.py](file:///workspace/backend/app/services/ocr/paddle_provider.py) | 本地 PaddleOCR；引擎进程级单例，按识别框 y 坐标排序还原阅读顺序 |
| [vlm_provider.py](file:///workspace/backend/app/services/ocr/vlm_provider.py) | 内网视觉模型；把页面 PNG 以 base64 塞进多模态 messages |
| [get_provider()](file:///workspace/backend/app/services/ocr/__init__.py#L28-L65) | 按 `OCR_PROVIDER` 选择并缓存；`auto` 时按 paddle → vlm 回退 |
| [describe()](file:///workspace/backend/app/services/ocr/__init__.py#L68-L78) | 健康检查用：报告配置值与实际生效的提供方 |

PaddleOCR 的 `_collect_lines()` 用递归方式收集「(文本, 置信度)」二元组，
以兼容 2.x 与 3.x 不同的返回结构——版本升级不会让识别静默返回空。

视觉模型的 system prompt 明确要求「逐字转写、禁止总结、禁止纠错、★▲ 原样保留」，
因为视觉模型默认倾向概括，而招标文件里一个星号都不能动。

### 4.4 招标文件抽取 [extractor.py](file:///workspace/backend/app/services/extractor.py)

| 函数 | 行号 | 职责 |
|------|------|------|
| [prescan()](file:///workspace/backend/app/services/extractor.py#L120-L133) | L120 | 正则预扫描废标条款、截止时间、保证金、预算，并汇总封面字段候选 |
| [_scan_identifiers()](file:///workspace/backend/app/services/extractor.py#L84-L117) | L84 | 项目名称/编号/招标人/代理机构的候选：前附表切单元格 + 正文「X（项目名称）」 |
| [_build_hint()](file:///workspace/backend/app/services/extractor.py#L181-L209) | L181 | 把各类候选拼成每个窗口的提示块 |
| [extract()](file:///workspace/backend/app/services/extractor.py#L212-L236) | L212 | 分窗抽取主流程 |
| [_merge()](file:///workspace/backend/app/services/extractor.py#L239-L352) | L239 | 多窗结果合并去重；**规则候选兜底补入星号项** |
| [_fill_scalars_from_prescan()](file:///workspace/backend/app/services/extractor.py#L468-L501) | L468 | 截止时间/保证金/预算/封面四个名称字段的兜底与归一 |
| [to_json()](file:///workspace/backend/app/services/extractor.py#L504-L505) / [from_json()](file:///workspace/backend/app/services/extractor.py#L508-L512) | L504/L508 | 与 `Tender.extracted_json` 互转 |

抽取采用「规则预扫描 + LLM 分窗」两步，而不是直接扔给模型：
预扫描给出高召回候选清单塞进每个窗口的 prompt，显著降低长文档漏项率。
合并阶段若预扫描命中的候选在模型输出里找不到，**直接补入** `star_requirements`。

废标条款的判定词表覆盖的是**真实公文的写法**，不只是 `★` 和「否决投标」：
后缀否定句「审核不通过的投标无效」「其响应文件无效」「将导致响应文件无效」、
拒收句「…将拒绝接收」「不予受理」、结论句「资格审查不合格」「废标」都算。
政府采购与竞争性磋商文件里几乎没有星号，靠这一层才捞得回来。

`bid_deadline` / `bid_bond` / `budget` 三个字段除了在 prompt 里给候选，
在 `_merge` 之后还要过一遍归一：模型漏答就从候选补，模型答成
「860 万元 投标截止时间：… 保证金：10 万元」这种粘连串时按候选纠正，
金额个数不为 1 一律视为脏值。

`project_name` / `project_code` / `tenderer` / `agency` 会直接印在标书封面上，
所以单独走 [_scan_identifiers()](file:///workspace/backend/app/services/extractor.py#L84-L117)：
先把前附表按 `|` 切成单元格，找到「项目名称 / 采购项目 / 采购人 / 代理机构」这类字段名，
取它右边第一个非空格；再用正文里的「就333（项目名称）」兜底。

为什么不用整行正则：前附表的款号列形如「第二章第 2.1 款」，中间带空格，
正则很容易错位，一旦错位就会把「封套上应载明的信息」整格当成项目名称——
这正是曾经出现在标书封面上的「333 项目编号：444 "于某时之前不得启封"」的来源。
[_clean_identifier()](file:///workspace/backend/app/services/extractor.py#L443-L451) 负责兜底清洗：
含 `|`、含「款/项目名称/项目编号」等结构词、含中文标点、超长、或编号里混入汉字，一律判脏，
脏值改用候选，候选也没有就留空（封面会退化成项目名，不会印一串错字）。

> 这是刻意的「偏心」设计：星号项误报的成本是人工看一眼，漏报的成本是废标。

抽取结果 Schema 定义在 [schemas.py](file:///workspace/backend/app/schemas.py#L13-L58)：
`TenderExtraction` 聚合 `StarRequirement` / `QualificationItem` / `ScoringItem`，
另有 `format_requirements` / `required_documents` / `response_points` / `notes` 四个字符串数组。

### 4.5 知识库 [knowledge.py](file:///workspace/backend/app/services/knowledge.py)
| 函数 | 行号 | 职责 |
|------|------|------|
| [ingest_document()](file:///workspace/backend/app/services/knowledge.py#L59-L98) | L59 | 解析 → 切片 → 向量化 → 落库；失败写 `doc.error` |
| [search()](file:///workspace/backend/app/services/knowledge.py#L175-L242) | L175 | 语义检索，返回带来源标题与页码的命中片段 |
| [_build_index()](file:///workspace/backend/app/services/knowledge.py#L145-L172) | L145 | 进程内向量矩阵缓存，脏标记驱动惰性重建 |
| [_to_bytes()](file:///workspace/backend/app/services/knowledge.py#L129-L135) | L129 | **写入时 L2 归一化**，检索时点积即余弦 |
| [format_context()](file:///workspace/backend/app/services/knowledge.py#L245-L261) | L245 | 把命中拼成给模型的素材块（带来源标注） |
| [_locate_pages()](file:///workspace/backend/app/services/knowledge.py#L110-L126) | L110 | 粗略反查切片来自第几页，用于溯源 |

用「SQLite 存向量 + numpy 内存矩阵」替代向量数据库，换取零运维成本。
适用上限约 5 万切片，超过应换 pgvector——只需替换 `search()` 内部实现。

换 embedding 模型会导致维度变化，`search()` 在维度不匹配时**直接抛错**而不是返回错误结果。

### 4.6 目录规划 [outline.py](file:///workspace/backend/app/services/outline.py)

单一入口 [build_outline()](file:///workspace/backend/app/services/outline.py#L76-L140)。

输出**扁平列表** `[{seq, level, title, intent, requirement_refs}]`，而不是嵌套树——
模型输出嵌套 JSON 时漏括号、层级错乱是高频故障，扁平结构鲁棒得多。

代码里对模型输出做了两层防御：
1. `requirement_refs` 用 `valid_refs` 集合过滤，防止模型编造 id（[outline.py#L111-L126](file:///workspace/backend/app/services/outline.py#L111-L126)）
2. `level` 强制收敛到 1 或 2，非法值兜底为 1

### 4.7 章节生成 [generator.py](file:///workspace/backend/app/services/generator.py)

| 函数 | 行号 | 职责 |
|------|------|------|
| [generate_section_content()](file:///workspace/backend/app/services/generator.py#L80-L128) | L80 | 检索素材 + 组装 prompt + 调用模型 |
| [rewrite_section_content()](file:///workspace/backend/app/services/generator.py#L130-L152) | L130 | 按指令改写，保持事实不变 |
| [_requirement_text()](file:///workspace/backend/app/services/generator.py#L161-L188) | L161 | 把 `S1,Q2,P3` 还原成可读的要求原文 |
| [_SYSTEM_SECTION()](file:///workspace/backend/app/services/generator.py#L155-L159) | L155 | 二级小节用更精简的 system prompt，避免写成一整章 |
| [progress_summary()](file:///workspace/backend/app/services/generator.py#L190-L199) | L190 | 已写章节清单（供后续衔接，当前未接入主流程） |

**防幻觉是本模块的核心**，prompt 中明确列出禁止编造的事实类型（资质编号、有效期、合同金额、
业绩数量等），缺失时输出 `【待补充：xxx】` 占位。这个约定在导出层有配套的统计与高亮：

- [PLACEHOLDER_PATTERN](file:///workspace/backend/app/services/exporter.py#L34-L34) + [count_pending_placeholders()](file:///workspace/backend/app/services/exporter.py#L236-L238)

### 4.8 合规校验 [compliance.py](file:///workspace/backend/app/services/compliance.py)

| 函数 | 行号 | 职责 |
|------|------|------|
| [check_compliance()](file:///workspace/backend/app/services/compliance.py#L66-L138) | L66 | 按 `requirement_refs` 反查章节，批量判定三态，写回 `project.compliance_json` |
| [_insufficient_input()](file:///workspace/backend/app/services/compliance.py#L146-L166) | L146 | 一条星号项都没抽到时返回 `status=insufficient_input`，不产出全零的"合格"报告 |
| [_build_ref_map()](file:///workspace/backend/app/services/compliance.py#L176-L185) | L176 | 要求编号 → 章节列表 |
| [_build_excerpts()](file:///workspace/backend/app/services/compliance.py#L187-L199) | L187 | 只摘取绑定章节的正文（每章 1500 字），避免全文塞爆上下文 |
| [load_report()](file:///workspace/backend/app/services/compliance.py#L168-L174) | L168 | 读取最近一次校验结果 |

三态判定：`covered` / `partial` / `missing`。模型未给出有效判断时**保守降级**：
有绑定章节→`partial`，无绑定章节→`missing`，把不确定性交给人工复核。

报告顶层还有 `status` / `message`：当招标文件没抽出任何星号项时返回
`insufficient_input`，前端显示「本次无法校验」而不是一排 0 —— 否则
「覆盖 0 / 缺失 0」看起来像"全部合规"，是最危险的一种假象。

批次大小 `BATCH_SIZE = 8`，控制单次 token 消耗。

### 4.9 Word 导出 [exporter.py](file:///workspace/backend/app/services/exporter.py)

| 函数 | 行号 | 职责 |
|------|------|------|
| [export_bid_document()](file:///workspace/backend/app/services/exporter.py#L37-L82) | L37 | 主入口：算导出计划 → 选模板 → 构建正文 → 交给 template 渲染 |
| [build_body_document()](file:///workspace/backend/app/services/exporter.py#L85-L96) | L85 | 把章节渲染成独立正文文档（Heading 1/2 + 公文版式），可按 `included_ids` 裁剪 |
| [_set_font()](file:///workspace/backend/app/services/exporter.py#L99-L110) | L99 | **通过 `w:rFonts` 的 `w:eastAsia` 设中文字体**（python-docx 默认设不了） |
| [_add_heading()](file:///workspace/backend/app/services/exporter.py#L113-L118) | L113 | 一/二级标题，映射到 `Heading 1/2` 供目录域抓取 |
| [_add_body()](file:///workspace/backend/app/services/exporter.py#L123-L159) | L123 | 正文渲染：去重章节标题，`【待补充】` 加粗；遇到 Markdown 表格块转真表格 |
| [_add_runs()](file:///workspace/backend/app/services/exporter.py#L163-L173) | L163 | 段落/单元格共用的写文字方法，占位片段自动加粗 |
| [_add_md_table()](file:///workspace/backend/app/services/exporter.py#L260-L294) | L260 | **Markdown 表格 → Word 表格**：认「表头 + 分隔行 + 数据行」，表头加粗居中、跨页重复，列对齐按 `:---:` 标记 |
| [_column_widths()](file:///workspace/backend/app/services/exporter.py#L310-L335) | L310 | **按内容长度分配列宽**：汉字算 2 个半角宽，取每列 75 分位算权重，每列保底 1.2cm，剩余按权重分；均分时「序号」会白占半页、长文本列被挤成竖缝 |
| [_fit_injected_tables()](file:///workspace/backend/app/services/template.py#L376-L400) | L376 | 注入正文后收拾表格版面：**列数 ≥ `WIDE_TABLE_COLS`(7) 的表自动转横向节**，再按所在节的正文区宽度等比缩放列宽 |
| [_wrap_landscape()](file:///workspace/backend/app/services/template.py#L433-L471) | L433 | 表格前后各插一个分节段落（Word 规则：带 `sectPr` 的段落是该节最后一个段落），前一节纵向收口、后一节横向；往后的正文由模板自己的节接管 |
| [_set_table_borders()](file:///workspace/backend/app/services/exporter.py#L224-L246) | L224 | 手写 `w:tblBorders`，不依赖模板里是否有 Table Grid 样式（正文元素是整段搬进企业模板的，样式名到主文档会失效） |
| [count_pending_placeholders()](file:///workspace/backend/app/services/exporter.py#L295-L297) | L295 | 统计未填占位，交付前必须清零 |

### 4.9b 导出计划 [export_plan.py](file:///workspace/backend/app/services/export_plan.py)

决定「这次导出件里出现哪些章节」。判定依据是招标文件**全文词频**，不是抽取字段是否为空——
抽取会漏字段（真实文件测试里预算、保证金、截止时间三个字段都漏过），拿字段当依据会删掉招标明确要求的章节。

| 函数 | 行号 | 职责 |
|------|------|------|
| [FEATURES](file:///workspace/backend/app/services/export_plan.py#L38-L52) | L38 | 招标特征词表：保证金、业绩、售后、培训、样品演示、评分办法 |
| [RULES](file:///workspace/backend/app/services/export_plan.py#L58-L90) | L58 | 章节标题正则 → 依赖哪个特征 → 省略时给人工看的理由 |
| [MANDATORY](file:///workspace/backend/app/services/export_plan.py#L91-L97) | L91 | 必备章白名单，按全称匹配（`承诺函` 而非裸词 `承诺`） |
| [build_plan()](file:///workspace/backend/app/services/export_plan.py#L104-L148) | L104 | 生成导出计划：逐章给 `included` 与 `reason` |
| [_judge()](file:///workspace/backend/app/services/export_plan.py#L166-L192) | L166 | 单章判定：必备章 → 命中规则 → 已绑定要求 → 主题词频 |
| [_keep_parents_of_included()](file:///workspace/backend/app/services/export_plan.py#L151-L163) | L151 | 父章被省但子章要输出时保留父章，避免孤儿小节 |

三道护栏，缺一条就可能把该有的章节删掉：

1. 只有标题命中规则、且该主题在招标全文一次都没出现，才隐藏；
2. 章节已绑定星号项/评分点（`requirement_refs` 非空）一律保留；
3. 必备章节（投标函、资格、报价、技术方案…）由 `MANDATORY` 白名单兜住，永不隐藏。
   招标正文不足 `MIN_TEXT_CHARS`（3000 字）时整体放弃判定，全部输出。

两个容易踩的细节：

- **词表放宽的方向是不对称的**。`FEATURES` 放宽只会让「招标提到该主题」更容易成立，
  结果是多保留章节（安全）；`RULES` 放宽会把该留的章节判成可省（危险）。
  所以 FEATURES 收同义词，RULES 只收标题里真正指向该主题的写法。
- **合并标题取「缺一不可」**。「售后服务及培训方案」同时命中两条规则，
  只有售后和培训在招标里都没出现才省略。只缺一个就整章删掉，
  等于把招标要的培训内容一起丢了。

被省掉的章节仍留在项目里，只是不进本次导出件；`auto_filter=false` 可一键关闭。

### 4.10 导出模板 [template.py](file:///workspace/backend/app/services/template.py)

负责导出件的外壳：封面、页眉页脚、目录、固定格式页全部来自企业自有模板。

| 函数 | 行号 | 职责 |
|------|------|------|
| [BODY_MARKER](file:///workspace/backend/app/services/template.py#L36-L36) | L36 | 正文注入锚点字符串，两阶段渲染的中转标记 |
| [TEMPLATE_VARIABLES](file:///workspace/backend/app/services/template.py#L43-L57) | L43 | 模板可用变量契约（也供前端提示） |
| [ensure_default_template()](file:///workspace/backend/app/services/template.py#L67-L113) | L67 | 首次启动生成内置默认模板（含封面、目录域、锚点、页脚） |
| [inspect_template()](file:///workspace/backend/app/services/template.py#L206-L231) | L206 | 扫描模板变量，返回已知/未知变量与是否含正文锚点；上传即校验 |
| [build_context()](file:///workspace/backend/app/services/template.py#L266-L316) | L266 | 构造渲染上下文（标量变量 + `by_title` + `sections`），按 `included_ids` 只暴露本次输出的章节 |
| [render()](file:///workspace/backend/app/services/template.py#L309-L337) | L309 | **两阶段渲染**：docxtpl 填变量 → python-docx 注入正文 |
| [_inject_body()](file:///workspace/backend/app/services/template.py#L339-L356) | L339 | 在锚点段落处插入正文元素，然后删掉锚点 |
| [_apply_linebreaks()](file:///workspace/backend/app/services/template.py#L233-L258) | L233 | 把 `w:t` 里的 `\n` 修补成 `<w:br/>`，否则多行变量在 Word 里不换行 |
| [ensure_heading_styles()](file:///workspace/backend/app/services/template.py#L372-L388) | L372 | 用户模板缺 `Heading 1/2` 时补样式，否则目录域抓不到标题 |

**为什么分两阶段**：docxtpl 官方的 `Subdoc` 在 Python 3.14 + 新版 docxcompose 上实测直接抛异常，
所以不用它，改为自己把正文 docx 的元素搬到锚点位置。`docxcompose` 仍是 `docxtpl` 的间接依赖
（import 时会被加载），但渲染链路不经过它。两阶段方案的另一好处是正文样式完全可控。
细节与踩坑记录见 [ARCHITECTURE.md](file:///workspace/docs/ARCHITECTURE.md#6-模板化导出exporterpy--templatepy)。

### 4.11 版本历史 [history.py](file:///workspace/backend/app/services/history.py)

两条防线：章节版本（精细）+ 整本快照（兜底）。

| 函数 | 行号 | 职责 |
|------|------|------|
| [snapshot_section()](file:///workspace/backend/app/services/history.py#L29-L68) | L29 | 追加章节版本；内容为空则不存（空版本无回滚价值） |
| [_prune()](file:///workspace/backend/app/services/history.py#L71-L91) | L71 | 只保留最近 `SECTION_VERSION_LIMIT` 个版本 |
| [list_versions()](file:///workspace/backend/app/services/history.py#L94-L101) | L94 | 按版本号倒序列出 |
| [restore_section_version()](file:///workspace/backend/app/services/history.py#L104-L121) | L104 | 回滚正文，**回滚本身也留一条记录**，可再撤销 |
| [snapshot_project()](file:///workspace/backend/app/services/history.py#L124-L158) | L124 | 整本存档；全空章节时跳过 |
| [apply_sections()](file:///workspace/backend/app/services/history.py#L171-L225) | L171 | **按标题原地复用章节**，避免 id 变化级联删掉历史版本 |
| [restore_project_snapshot()](file:///workspace/backend/app/services/history.py#L228-L243) | L228 | 恢复前先自动存档，避免「恢复错了」不可逆 |

**核心陷阱**：最初「重建目录」和「恢复快照」都是先删全部章节再新建，
章节 id 一变，`SectionVersion` 的 `cascade="all, delete-orphan"` 就把历史版本全删了 ——
保护内容的功能反过来成了删数据的元凶。`apply_sections()` 按标题复用章节解决这个问题，
副产品是「重建目录时标题未变的章节会保留正文」。

快照点分布：`generate` / `rewrite` / `manual` / `rollback` 四个来源，
分别在 [api/project.py](file:///workspace/backend/app/api/project.py) 的三个写端点与 [jobs.py](file:///workspace/backend/app/jobs.py) 的批量生成作业里触发。

### 4.12 认证与账号 [auth.py](file:///workspace/backend/app/services/auth.py)

不引 PyJWT / passlib，全部用标准库实现，保持「零额外依赖」。

| 函数 | 行号 | 职责 |
|------|------|------|
| [hash_password()](file:///workspace/backend/app/services/auth.py#L65-L70) | L65 | `pbkdf2_hmac` + 随机盐，输出 `pbkdf2_sha256$20万轮$盐$摘要` |
| [verify_password()](file:///workspace/backend/app/services/auth.py#L72-L83) | L72 | 解析出盐与轮数重算比对，`hmac.compare_digest` 防时序侧信道 |
| [generate_password()](file:///workspace/backend/app/services/auth.py#L85-L92) | L85 | 首次启动用的随机初始密码（去掉易混淆字符） |
| [get_secret()](file:///workspace/backend/app/services/auth.py#L32-L62) | L32 | 取 `AUTH_SECRET`；未配置则生成并写入 `data/.secret_key`（600） |
| [create_token()](file:///workspace/backend/app/services/auth.py#L108-L122) | L108 | 自实现 HS256 JWT，载荷 `sub/username/role/iat/exp` |
| [decode_token()](file:///workspace/backend/app/services/auth.py#L128-L150) | L128 | 校验签名与过期，失败抛 [TokenError](file:///workspace/backend/app/services/auth.py#L124) |
| [validate_role()](file:///workspace/backend/app/services/auth.py#L156-L162) | L156 | 角色白名单：`admin` / `editor` / `viewer` |

角色常量为模块级：[ROLES](file:///workspace/backend/app/services/auth.py#L152)、
[WRITE_ROLES](file:///workspace/backend/app/services/auth.py#L153)。

请求侧在 [deps.py](file:///workspace/backend/app/deps.py)：

| 函数 | 行号 | 职责 |
|------|------|------|
| [get_current_user()](file:///workspace/backend/app/deps.py#L27-L60) | L27 | 解令牌 → **重新查库取用户**（不信令牌里的 role）→ 校验 `is_active` |
| [require_user()](file:///workspace/backend/app/deps.py#L63-L73) | L63 | 登录即可读；非 `GET/HEAD/OPTIONS` 要求 `role ∈ WRITE_ROLES` |
| [require_admin()](file:///workspace/backend/app/deps.py#L76-L78) | L76 | 用户管理专用 |

**为什么按 HTTP 方法判权**：`main.py` 里把 `require_user` 一次性挂到全部业务路由，
新增端点默认就受保护。若改为逐端点标注，漏标是必然发生的。

**为什么每次查库**：停用账号、改角色必须立即生效。若信令牌，一个离职员工的令牌
在有效期内仍能改标书。

### 4.13 事实核对 [factcheck.py](file:///workspace/backend/app/services/factcheck.py)

生成后对正文做一次**确定性**核对：金额 / 日期 / 证书编号 / 百分比必须在
「知识库切片 + 招标原文」里找得到，否则判为无出处，默认遮罩成 `【待补充】`。

| 函数 | 行号 | 职责 |
|------|------|------|
| [FACT_PATTERNS](file:///workspace/backend/app/services/factcheck.py#L51-L56) | L51 | 四类事实的正则。**验收脚本直接 import 这一份**，避免运行期与验收期两套口径 |
| [norm()](file:///workspace/backend/app/services/factcheck.py#L59-L61) | L59 | 全角转半角、去标点空白、转小写 |
| [build_corpus()](file:///workspace/backend/app/services/factcheck.py#L64-L72) | L64 | 事实边界 = 全部 `KnowledgeChunk.text` + `Tender.raw_text` |
| [scan()](file:///workspace/backend/app/services/factcheck.py#L75-L101) | L75 | 词级 + 关联级两重校验；`relations=False` 可只做词级 |
| [mask()](file:///workspace/backend/app/services/factcheck.py#L103-L133) | L103 | 按匹配区间替换成占位；关联错误与词级缺失的提示语不同 |
| [apply()](file:///workspace/backend/app/services/factcheck.py#L130-L155) | L130 | 单章入口：命中即遮罩并写 `fact_warnings`；关闭遮罩时只记录，交给导出闸门 | 
| [apply_project()](file:///workspace/backend/app/services/factcheck.py#L158-L169) | L158 | 整本重跑（改配置后补跑历史数据） |
| [unhandled()](file:///workspace/backend/app/services/factcheck.py#L182-L189) | L182 | 未处理的事实清单，导出闸门用 |

接线点：`api/project.py` 的 `generate_section` / `rewrite_section` / `update_section`，
以及 `jobs.generate_all_job`（批量生成时 `build_corpus` 只算一次）。

**为什么不用 prompt 解决**：模型「不编造」是概率问题，而标书里的假金额是法律风险。
这道闸的意义是把「相信模型」换成「可判定的比对 + 可以在导出前数出来的待办」。

**为什么要保留原值**：遮罩不是删除，是转人工。占位里写清「原写 486 万元，素材中无出处」，
业务人员才能判断是「素材缺失」还是「模型写错」。

### 4.14 关联校验 [factgraph.py](file:///workspace/backend/app/services/factgraph.py)

词级校验只能回答「这个数字有没有出现过」，回答不了「这个数字是不是这个主体的」。
本模块把「主体 + 事实」当作一条边，抓张冠李戴。

| 函数 | 行号 | 职责 |
|------|------|------|
| [orgs_in()](file:///workspace/backend/app/services/factgraph.py#L58-L70) | L58 | 句内机构名抽取，剥掉「本项目由」「投标人为」等引导词，过滤代词 |
| [bindings()](file:///workspace/backend/app/services/factgraph.py#L73-L90) | L73 | 把事实绑定到主体：句内优先，句内没有则继承同段上文 |
| [_build()](file:///workspace/backend/app/services/factgraph.py#L93-L116) | L93 | 从语料抽边，返回 `(主体集合, (主体,事实) 集合)`；`lru_cache` 按语料缓存 |
| [mismatches()](file:///workspace/backend/app/services/factgraph.py#L119-L150) | L119 | 三条件判定：主体存在 ✓、事实存在 ✓、共现 ✗ → 关联错误 |

判定所需的三个条件缺一不可，这是压误伤的关键：
事实不存在属于词级问题（交给 `factcheck`），主体不存在视为新主体，都不在
本模块判错配，避免把子公司、简称误伤成编造。

### 4.15 算术自洽 [arith.py](file:///workspace/backend/app/services/arith.py)

报价数字之间的自相矛盾：分项之和不等于合计、单价乘数量不等于金额、大小写不一致。
这类问题**不遮罩**（无从判断哪个数错），只标记并进入导出闸门。

| 函数 | 行号 | 职责 |
|------|------|------|
| [parse_capital()](file:///workspace/backend/app/services/arith.py#L92-L131) | L92 | 中文大写金额 → 元（支持亿/万/仟/佰/拾/角/分） |
| [restore_placeholders()](file:///workspace/backend/app/services/arith.py#L51-L66) | L51 | 从占位里还原「原写 …」，让遮罩后的算术校验依然有效 |
| [tables()](file:///workspace/backend/app/services/arith.py#L115-L135) | L115 | 从 Markdown 文本切出表格，跳过 `---` 分隔行 |
| [check_table_math()](file:///workspace/backend/app/services/arith.py#L153-L219) | L153 | 单价×数量、分项之和两条规则；单位不同则跳过以免误判 |
| [check_capital()](file:///workspace/backend/app/services/arith.py#L222-L256) | L222 | 同句内大小写金额比对 |
| [check()](file:///workspace/backend/app/services/arith.py#L259-L261) | L259 | 汇总入口 |

容差：`max(1 元, 1%)`，用于吸收四舍五入。只在表头同时具备「数量/单价/金额」
或存在「合计/总计」行时才判定，文本段落的自由表述不校验——宁可漏报不误报。

### 4.16 导出闸门

`api/project.py` 的 `export_project` 在 `FACT_BLOCK_EXPORT=true` 且
`factcheck.unhandled(project)` 非空时返回 409，列出章节与数值；
`force=true` 显式放行。自动遮罩开启时 unhandled 恒为空，闸门不会误伤正常导出。

---

## 五、API 层

路由层只做参数校验与编排，业务逻辑一律下沉到 `services/`。

| 文件 | 前缀 | 主要端点 |
|------|------|----------|
| [auth.py](file:///workspace/backend/app/api/auth.py) | `/api/auth` | `POST /login`、`GET /me`、`POST /password`、`GET/POST /users`、`PATCH/DELETE /users/{id}` |
| [system.py](file:///workspace/backend/app/api/system.py) | `/api/system` | `GET /health?probe_model=` |
| [knowledge.py](file:///workspace/backend/app/api/knowledge.py) | `/api/knowledge` | `POST /documents`、`GET /documents`、`POST /search`、`GET /stats` |
| [tender.py](file:///workspace/backend/app/api/tender.py) | `/api/tenders` | `POST ""`、`GET /{id}`、`POST /{id}/reparse` |
| [template.py](file:///workspace/backend/app/api/template.py) | `/api/templates` | `GET ""`、`POST ""`、`GET /variables`、`POST /{id}/preview` |
| [history.py](file:///workspace/backend/app/api/history.py) | `/api` | `/sections/{id}/versions`、`.../restore`、`/projects/{id}/snapshots` |
| [project.py](file:///workspace/backend/app/api/project.py) | `/api` | `/projects`、`/projects/{id}/outline`、`/sections/{id}/generate`、`/projects/{id}/export` 等 |

几个值得注意的端点实现：

- [login()](file:///workspace/backend/app/api/auth.py#L25-L46) — 用户名不存在与密码错误统一返回同一话术，防用户名枚举；成功时更新 `last_login_at`
- [update_user()](file:///workspace/backend/app/api/auth.py#L114-L151) / [delete_user()](file:///workspace/backend/app/api/auth.py#L154-L176) — **最后一个启用管理员的保护**：降级、停用、删除前统计启用 admin 数，只剩一个直接 400；同时禁止停用/删除自己
- [upload_tender()](file:///workspace/backend/app/api/tender.py#L35-L62) — 上传后立即返回，解析走 `background.add_task(parse_tender_job, id)`
- [build_outline()](file:///workspace/backend/app/api/project.py#L88-L128) — 重建目录前显式删除旧章节，避免残留串位
- [generate_section()](file:///workspace/backend/app/api/project.py#L155-L198) — 同步执行，失败时把错误写进 `section.error` 再抛 502
- [upload_template()](file:///workspace/backend/app/api/template.py#L59-L103) — **上传即校验**：缺 `{{ content }}` 直接 400 并删除落盘文件
- [export_project()](file:///workspace/backend/app/api/project.py#L288-L325) — `template_id` 为 0/空时用内置模板，否则用企业模板

---

## 六、后台作业 [jobs.py](file:///workspace/backend/app/jobs.py)

FastAPI 的 `BackgroundTasks` 在请求返回后同进程执行，**请求级会话已关闭**，
所以每个作业必须自己 `SessionLocal()` 开会话。

| 作业 | 行号 | 触发点 |
|------|------|--------|
| [parse_tender_job()](file:///workspace/backend/app/jobs.py#L21-L59) | L21 | 上传招标文件、重新解析 |
| [ingest_knowledge_job()](file:///workspace/backend/app/jobs.py#L62-L68) | L62 | 上传知识库文档 |
| [generate_all_job()](file:///workspace/backend/app/jobs.py#L71-L108) | L71 | 批量生成全部空章节 |
| [compliance_job()](file:///workspace/backend/app/jobs.py#L111-L135) | L111 | 异步合规校验 |

所有作业统一模式：`with SessionLocal() as db:` → 逐项 try/except → 单条失败不中断整批 →
失败原因落 `error` 字段 → 前端轮询 `status`。

---

## 七、模块依赖关系

```
main.py
 ├─ config.py ────────────── 全局单例 settings
 ├─ db.py ────────────────── 引擎 / 会话 / Base / 增量补列
 ├─ main.py 的 bootstrap_admin() ── 首次启动建管理员（services/auth.py 提供哈希与随机密码）
 ├─ deps.py ──────────────── require_user / require_admin（挂到下列业务路由）
 ├─ api/auth.py ──────────── services/auth.py, deps.get_current_user, models.User
 ├─ api/system.py  ───────── llm.health(), ocr.describe()
 ├─ api/knowledge.py ─────── knowledge, jobs.ingest_knowledge_job
 ├─ api/tender.py ────────── extractor, knowledge, jobs.parse_tender_job
 └─ api/project.py ───────── extractor, outline, generator, compliance, exporter, jobs
                                │
                                ▼
                        services/*
                          ├─ auth.py ───────────> models（users 表）
                          ├─ parser.py ──> ocr/ ──> llm.py（vlm 时）
                          ├─ extractor.py ───────> llm.py
                          ├─ outline.py ─────────> llm.py
                          ├─ knowledge.py ───────> llm.py
                          ├─ generator.py ───────> llm.py, knowledge.py
                          ├─ compliance.py ──────> llm.py
                          ├─ exporter.py ────────> template.py（正文交给模板渲染）
                          ├─ template.py ────────> docxtpl / python-docx
                          └─ history.py ─────────> models（章节版本 / 项目快照）
```

依赖规则：
- `services/` **不得** import `api/`（单向依赖）
- 只有 [llm.py](file:///workspace/backend/app/services/llm.py) 允许发起对外 HTTP 请求
- `deps.py` 依赖 `services/auth.py` 与 `models.User`，被 `api/*` 与 `main.py` 引用；
  `services/auth.py` **不** import `deps.py`（避免环）
- `services/auth.py` 只用到标准库 `hashlib/hmac/secrets/base64/json`，不引第三方 JWT 库
- `parser.py` 在函数内部延迟 import `ocr`，避免 `ocr → llm` 与 `parser` 形成导入环
- `models.py` 不依赖任何 service，避免循环导入
- `db.init_db()` 内部延迟 import `models`，规避导入环

---

## 八、前端 [frontend/](file:///workspace/frontend)

原生 JS 单页，无构建步骤，由 FastAPI 以静态资源托管（[main.py#L107-L112](file:///workspace/backend/app/main.py#L107-L112)）。

| 文件 | 职责 |
|------|------|
| [index.html](file:///workspace/frontend/index.html) | 登录遮罩 + 四个视图：知识库 / 招标解析 / 标书生成 / 用户管理（仅管理员可见） |
| [app.js](file:///workspace/frontend/app.js) | 全部交互逻辑，无依赖 |
| [style.css](file:///workspace/frontend/style.css) | 深色主题，CSS 变量集中在 `:root` |

关键交互：
- [bootstrap()](file:///workspace/frontend/app.js#L987-L999) — 启动先查 `localStorage` 里的令牌：无令牌弹登录框，有令牌则 `GET /api/auth/me` 验证后才 `startApp()`
- [applyUser()](file:///workspace/frontend/app.js#L32-L42) — 根据 `role` 控制 `.admin-only` 元素显隐；`must_change_password` 时弹提示
- [api()](file:///workspace/frontend/app.js#L65-L87) — fetch 封装，自动附加 `Authorization: Bearer`；**401 统一清令牌并弹回登录框**，统一抛 `detail` 错误信息
- `loadKnowledge` / `loadTenders` / `loadProjects` — 加载后**若存在处理中项则自我轮询**
- [loadUsers()](file:///workspace/frontend/app.js#L862-L940) — 用户管理列表，行内改角色 / 启停 / 重置密码
- `pollProject()` — 批量生成期间每 3 秒刷新，且**只在编辑框为空时回填**，不打断用户输入
- `renderCompliance()` — 渲染三态报告

---

## 九、运行方式

### 快速启动

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/pip install -r backend/requirements-ocr.txt   # 可选：扫描件 OCR

cp backend/.env.example backend/.env
# 编辑 LLM_BASE_URL / LLM_MODEL / LLM_EMBED_MODEL（OCR 默认 auto）
# 首次部署建议同时设 ADMIN_INITIAL_PASSWORD，否则随机密码只在启动日志打印一次

cd backend && ../.venv/bin/python -m uvicorn app.main:app --port 8080
```

访问 `http://localhost:8080`，用 `admin` + 密码登录；API 文档在 `/docs`。
除 `POST /api/auth/login` 与 `GET /api/ping` 外，所有接口都要求 `Authorization: Bearer <token>`。

### 无模型时的本地联调

```bash
python backend/scripts/mock_llm.py --port 9011     # 终端 A
# .env 里 LLM_BASE_URL=http://127.0.0.1:9011/v1
cd backend && ../.venv/bin/python -m uvicorn app.main:app --port 8080   # 终端 B
python backend/scripts/smoke_test.py --base http://127.0.0.1:8080 \
  --username admin --password 你的密码                                   # 终端 C
```

[mock_llm.py](file:///workspace/backend/scripts/mock_llm.py) 按 prompt 关键词返回结构化假数据，
并支持多模态请求（`_has_image` 判定后返回模拟 OCR 文本），因此能验证扫描件链路。
[smoke_test.py](file:///workspace/backend/scripts/smoke_test.py) 会造一份招标文件、一份业绩资料，
以及一份「只有图片、没有文本层」的扫描件 PDF（`make_scanned_pdf`），
跑完 解析→OCR→目录→生成→校验→导出 全流程并落盘 .docx。

### 安装可选的本地 OCR

```bash
.venv/bin/pip install -r backend/requirements-ocr.txt
```

不装也能跑：`OCR_PROVIDER=auto` 会回退到内网视觉模型；两者都不可用时扫描件会明确报错。

### Docker

```bash
cp backend/.env.example backend/.env && vi backend/.env
mkdir -p backend/data
docker compose up -d --build
```

---

## 十、配置项速查

定义在 [config.py](file:///workspace/backend/app/config.py#L10-L56)，全部可用环境变量覆盖。
完整说明见 [部署指南](file:///workspace/docs/DEPLOY.md#四第三步配置项说明)。

| 分组 | 关键项 |
|------|--------|
| 模型 | `LLM_BASE_URL`、`LLM_MODEL`、`LLM_EMBED_MODEL`、`LLM_TIMEOUT`、`LLM_MAX_TOKENS`、`LLM_CONTEXT_CHARS` |
| 检索 | `CHUNK_SIZE`、`CHUNK_OVERLAP`、`RETRIEVAL_TOP_K`、`RETRIEVAL_MIN_SCORE` |
| 生成 | `SECTION_DEFAULT_WORDS` |
| 版本 | `SECTION_VERSION_LIMIT`（每章保留的最近版本数） |
| OCR | `OCR_PROVIDER`、`OCR_MIN_CHARS_PER_PAGE`、`OCR_DPI`、`OCR_MAX_PAGES`、`OCR_VLM_MODEL` |
| 认证 | `AUTH_ENABLED`、`AUTH_SECRET`、`AUTH_TOKEN_TTL_MINUTES`、`ADMIN_USERNAME`、`ADMIN_INITIAL_PASSWORD` |
| 服务 | `HOST`、`PORT`、`DATA_DIR` |

**最容易配错的是 `LLM_CONTEXT_CHARS`**：它必须小于模型的上下文窗口。
32K 模型对应约 24000 字符，配大了会直接报错。

---

## 十一、代码阅读建议路径

按这个顺序读，能不跳步地理解整个系统：

1. [models.py](file:///workspace/backend/app/models.py) — 先看懂 9 张表和 `requirement_refs`
2. [schemas.py](file:///workspace/backend/app/schemas.py) — 看懂 `TenderExtraction` 的结构
3. [parser.py](file:///workspace/backend/app/services/parser.py) + [ocr/](file:///workspace/backend/app/services/ocr) — 文件怎么变成文本（含扫描件处理）
4. [extractor.py](file:///workspace/backend/app/services/extractor.py) — 文本怎么变成结构化数据
5. [outline.py](file:///workspace/backend/app/services/outline.py) — 要求怎么分配到章节
6. [generator.py](file:///workspace/backend/app/services/generator.py) — 章节怎么生成（重点看 prompt）
7. [compliance.py](file:///workspace/backend/app/services/compliance.py) — 怎么检查漏项
8. [exporter.py](file:///workspace/backend/app/services/exporter.py) — 正文怎么渲染成 Word
9. [template.py](file:///workspace/backend/app/services/template.py) — 企业模板怎么接管外壳（两阶段渲染）
10. [history.py](file:///workspace/backend/app/services/history.py) — 内容怎么做到不会丢（版本 + 快照）
11. [services/auth.py](file:///workspace/backend/app/services/auth.py) + [deps.py](file:///workspace/backend/app/deps.py) — 口令与令牌怎么校验、写权限怎么拦（很短，10 分钟）
12. [jobs.py](file:///workspace/backend/app/jobs.py) + [api/project.py](file:///workspace/backend/app/api/project.py) — 怎么串成产品流程
