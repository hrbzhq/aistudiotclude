# 商务智能体 · 私有化 AI 标书生成平台

面向企业投标场景的**纯私有化** AI 标书生成系统。所有招标文件、企业资质、业绩数据都留在自有服务器内，
只把文本送给内网模型服务，不出企业边界。

核心工作流：

```
招标文件上传 → 结构化解析 → 目录规划 → 章节生成 → AI 改写 → 合规校验 → Word 导出
```

## 能力范围

| 模块 | 说明 |
|------|------|
| 招标文件解析 | PDF/Word 自动抽取项目信息、**星号项/否决项**、资质门槛、评分细则、格式要求、截止时间 |
| **扫描件 OCR** | 逐页判断文本密度，扫描页自动转图识别；支持 PaddleOCR 与内网视觉模型两种后端 |
| 目录规划 | 依据招标要求自动生成两级标书目录，并把每条要求强制分配到具体章节 |
| 章节生成 | 结合企业知识库 RAG 检索素材，逐章起草正文 |
| AI 改写 | 按指令重写章节（更简洁 / 强化技术细节 / 贴合评分点） |
| 合规校验 | 逐条核查星号项是否被响应，输出 **已响应 / 部分响应 / 未响应** 三态报告 |
| 模板化导出 | 上传企业自有 Word 模板，在 `{{ content }}` 位置注入正文；封面、页眉页脚、固定格式页由模板决定 |
| 版本历史 | 每次生成/改写/手工保存自动存版本，可预览与回滚；重建目录前自动存档整本标书 |
| 企业知识库 | 资质证书、业绩合同、技术方案入库并向量化，支持语义检索 |
| 认证与权限 | 账号密码登录 + JWT；三种角色（管理员 / 投标专员 / 只读），写操作按角色拦截 |
| **事实核对** | 正文里的金额/日期/证书编号/百分比必须在素材里有出处，找不到就自动换成「待补充」，并拦截带编造事实的导出 |

## 快速开始

```bash
# 1. 安装依赖
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt

# 1b.（可选）安装本地 OCR，用于扫描版招标文件
.venv/bin/pip install -r backend/requirements-ocr.txt

# 2. 配置模型服务（内网 OpenAI 兼容网关）
cp backend/.env.example backend/.env
# 编辑 backend/.env，填写 LLM_BASE_URL / LLM_MODEL / LLM_EMBED_MODEL

# 3. 启动
cd backend
../.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

首次启动会自动创建管理员账号，**随机密码只打印一次**，请立即记录：

```bash
# 也可以固定初始密码（推荐，便于自动化部署）
ADMIN_INITIAL_PASSWORD='改成你自己的密码' ../.venv/bin/python -m uvicorn app.main:app --port 8080
```

浏览器打开后先登录。登录后建议立刻「修改密码」。

访问 <http://localhost:8080> 使用界面，<http://localhost:8080/docs> 查看 API 文档。

### 没有模型也能先跑通

```bash
# 终端 A：启动 Mock 模型（返回假数据，仅供联调）
python backend/scripts/mock_llm.py --port 9011
# 把 backend/.env 里的 LLM_BASE_URL 改成 http://127.0.0.1:9011/v1

# 终端 B：启动服务
cd backend && ../.venv/bin/python -m uvicorn app.main:app --port 8080

# 终端 C：端到端自测
python backend/scripts/smoke_test.py --base http://127.0.0.1:8080
```

冒烟测试会造一份招标文件与业绩资料，跑完 解析→目录→生成→校验→导出 全流程并落盘 .docx。

## 目录结构

```
.
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI 入口，挂载路由与前端静态资源
│   │   ├── config.py            全部配置项，环境变量覆盖
│   │   ├── db.py                引擎 / 会话 / 建表
│   │   ├── models.py            ORM：知识库、招标文件、标书项目、章节
│   │   ├── schemas.py           Pydantic：API 出入参 + 抽取结果 Schema
│   │   ├── jobs.py              后台作业（解析、入库、批量生成、校验）
│   │   ├── api/                 HTTP 路由层，只做校验与编排
│   │   │   ├── system.py        健康检查（含模型连通性探测）
│   │   │   ├── knowledge.py     知识库上传/列表/删除/检索
│   │   │   ├── tender.py        招标文件上传/解析/详情
│   │   │   └── project.py       目录、章节生成、改写、校验、导出
│   │   └── services/            领域服务层
│   │       ├── llm.py           OpenAI 兼容客户端（chat / JSON / embed / 视觉）
│   │       ├── parser.py        PDF/DOCX 解析、逐页 OCR 判定、切片
│   │       ├── ocr/             扫描件识别（paddle 本地 / vlm 视觉模型，可插拔）
│   │       ├── extractor.py     招标文件结构化抽取（规则预扫描 + LLM）
│   │       ├── knowledge.py     知识库入库与向量检索
│   │       ├── outline.py       目录规划
│   │       ├── generator.py     章节生成与改写
│   │       ├── compliance.py    星号项响应核查
│   │       ├── history.py       章节版本历史与标书快照
│   │       ├── auth.py          密码哈希 / JWT / 角色定义
│   │       ├── exporter.py      正文渲染（标题层级 + 公文版式）
│   │       ├── export_plan.py   按招标特征决定哪些章节进导出件
│   │       └── template.py      导出模板：内置模板生成、上传校验、两阶段渲染
│   ├── scripts/
│   │   ├── mock_llm.py          Mock 模型服务（含视觉请求，联调用）
│   │   ├── sim_llm.py           模拟 gemma-4-26b-a4b-it（预演验收，按型号档位仿真）
│   │   └── smoke_test.py        端到端冒烟测试（含扫描件用例）
│   ├── requirements.txt
│   ├── requirements-ocr.txt     可选：本地 OCR 依赖
│   └── .env.example
├── frontend/                    原生 JS 单页界面（无构建步骤）
├── docs/
│   ├── ARCHITECTURE.md          架构设计、数据模型、Prompt 策略
│   └── DEPLOY.md                私有化部署、模型选型、运维
├── acceptance/                  验收：真实文件标注 + 自动比对
│   ├── labels/                  人工标注（金标准，可直接编辑）
│   ├── data_real/               由 labels 生成的数据集（运行产物，不入库）
│   ├── scripts/                 prepare_real_dataset.py / run_acceptance.py
│   └── report/                  历次验收报告（md/json 存档，docx 可重跑）
├── scripts/                     项目级工具（不是服务的一部分）
│   ├── build_deliverables.py    重建交付物：三份标书 + 汇报 Word
│   └── package.py               打纯净版 / 演示版发布包
├── deliverables/                生成的交付物（运行产物，不入库）
├── Dockerfile
└── docker-compose.yml
```

## API 速览

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/auth/login` | 登录，返回 JWT（唯一免登录的业务接口） |
| GET | `/api/auth/me` | 当前用户 |
| POST | `/api/auth/password` | 修改自己的密码 |
| GET/POST | `/api/auth/users` | 用户列表 / 新建（仅管理员） |
| PATCH/DELETE | `/api/auth/users/{id}` | 改角色、停用、重置密码 / 删除（仅管理员） |
| GET | `/api/ping` | 存活探针（免登录，供容器 healthcheck） |
| GET | `/api/system/health?probe_model=true` | 健康检查，探测模型服务与 OCR 能力 |
| GET | `/api/system/ocr` | 查看当前生效的 OCR 提供方 |
| POST | `/api/knowledge/documents` | 上传知识库文档（multipart） |
| GET | `/api/knowledge/documents` | 文档列表 |
| POST | `/api/knowledge/search` | 语义检索 |
| POST | `/api/tenders` | 上传招标文件，后台解析 |
| GET | `/api/tenders/{id}` | 查看结构化抽取结果 |
| POST | `/api/projects` | 基于招标文件创建标书项目 |
| POST | `/api/projects/{id}/outline` | 生成/重建目录 |
| POST | `/api/sections/{id}/generate` | 生成单章节 |
| POST | `/api/sections/{id}/rewrite` | AI 改写 |
| POST | `/api/projects/{id}/generate` | 批量生成全部空章节（后台） |
| POST | `/api/projects/{id}/compliance` | 运行合规校验 |
| GET | `/api/templates` | 导出模板列表（含内置默认模板） |
| POST | `/api/templates` | 上传企业自有模板（校验 `{{ content }}` 锚点） |
| GET | `/api/templates/variables` | 模板可用变量清单 |
| GET | `/api/sections/{id}/versions` | 章节历史版本列表 |
| POST | `/api/sections/{id}/versions/{vid}/restore` | 回滚到指定版本 |
| GET | `/api/projects/{id}/snapshots` | 标书整体快照列表 |
| POST | `/api/projects/{id}/snapshots/{sid}/restore` | 从快照恢复整本标书 |
| GET | `/api/projects/{id}/export-plan` | 导出计划：本次输出哪些章节、被省的为什么省 |
| POST | `/api/projects/{id}/export` | 导出 Word（`template_id` 选模板，`auto_filter` 控制是否按招标筛选章节） |

完整定义见 `/docs`（Swagger UI）。

## 设计上必须知道的四件事

1. **AI 不编造事实**。资质编号、证书有效期、合同金额、业绩数据一律要求来自知识库素材，
   缺失时输出 `【待补充：xxx】` 占位。导出前用 `/api/projects/{id}/pending-placeholders` 统计剩余占位数，必须清零。
2. **合规校验是参考，不是免责**。AI 判定 `covered` 也可能实际不满足，递交前必须人工复核，
   尤其是星号项与格式、密封、签章要求。
3. **导出件必须人工排版终审**。系统保证结构、标题层级、目录域可用，但字体微调、签章位置、
   装订顺序仍需按招标文件逐项核对。
4. **OCR 缺口会被显式告警，不能忽略**。扫描页识别失败时，招标详情页会出现橙色「识别提示」横幅，
   列出具体页码。这些页里可能就藏着星号项，务必对照原件人工补看。

## 权限模型

| 角色 | 读 | 写 | 用户管理 |
|------|----|----|---------|
| `admin` 管理员 | ✅ | ✅ | ✅ |
| `editor` 投标专员 | ✅ | ✅ | ❌ |
| `viewer` 只读 | ✅ | ❌ | ❌ |

「写」按 HTTP 方法判定：`GET/HEAD/OPTIONS` 视为读，其余视为写。这样只需一个依赖挂到全部业务路由，
不必逐个端点标注，漏标的概率最低。

停用账号或调整角色会**立即生效**——每次请求都以数据库里的当前状态为准，不信任令牌里写入的旧角色。

## 事实核对：编造事实的最后一道闸

模型最危险的行为不是写得差，而是**写出素材里没有的数字**——合同金额、证书编号、有效期、下浮率。
Prompt 里写「禁止编造」只能降低概率，不能归零，所以系统在生成后做一次确定性核对：

1. **允许的事实来源只有两处**：企业知识库全文 + 招标文件原文，都在系统自己手里
2. 正文里出现、但在上述来源中找不到的 `金额 / 日期 / 证书编号 / 百分比` 一律判为无出处
3. 默认**自动遮罩**：换成 `【待补充：金额（原写 486 万元，素材中无出处）】`，
   原值保留在占位里便于核对，同时记录到章节并显示在界面上（`⚠N` 徽标 + 黄色提示条）
4. **关联校验（图谱式）**：金额、编号都在素材里，但被安到错误的主体上（张冠李戴）
   同样会被抓出。判定条件是「主体 ✓ + 事实 ✓ + 两者在素材中从未同时出现」，
   遮罩提示会写明「与「某某公司」在素材中无对应记录」。主体按行绑定，
   跨行、跨表格单元格（合并单元格写法）都能对上
5. **算术自洽**：分项加起来不等于合计、单价×数量不等于金额、中文大写与阿拉伯数字不一致，
   全部标出来。这三类**不遮罩**（不知道该改哪个数），但会拦住导出
6. **导出闸门**：若关闭自动遮罩，或存在未处理的算术问题，导出直接返回 409，
   列出具体章节与数值，必须人工确认后带 `force=true` 才能出件

这样「编造」就被转成了「显性待办」，而待补充占位在导出前是可以数出来的
（`GET /api/projects/{id}/pending-placeholders`）。

> 注意这是**可判定的比对，不是语义核对**：素材里换个写法的正确事实也可能被遮罩，
> 所以遮罩结果必须人工过一遍。它的价值是把「核对整篇标书」缩成「核对几十个词」。

相关配置：`FACT_CHECK_ENABLED`、`FACT_AUTO_MASK`、`FACT_BLOCK_EXPORT`（见 `.env.example`）。

## 用企业自己的 Word 模板导出

系统默认带一份内置模板，但企业通常有自己的封面、页眉页脚和固定格式页。做法：

1. 用 Word 打开你现有的标书模板
2. 在需要放正文的位置，单独插入一段，内容写 `{{ content }}`
3. 其它位置可以放变量，如 `{{ project_name }}`、`{{ tenderer }}`、`{{ bidder_name }}`、`{{ date }}`
4. 在界面「标书生成 → 上传企业模板」上传，导出时选择该模板

可用变量见 `GET /api/templates/variables`。想直接把某个章节的原样内容放到固定格式页，
用 `{{ by_title["1.1 投标函"] }}`。

> 上传时会自动校验：缺少 `{{ content }}` 的模板会被拒绝，拼错的变量名会在界面上提示出来。

## 内容不会丢

两条防线，覆盖所有会改内容的路径：

- **章节版本**：AI 生成、AI 改写、手工保存、回滚，每次都会追加一条版本记录。
  编辑器里点「历史版本」可预览任意版本并一键回滚，默认保留最近 30 个。
- **标书快照**：点「标书快照」可手动存档；更重要的是**重建目录前会自动存档整本标书**。
  重建目录时标题未变的章节会保留原有正文与历史版本，被移除的章节则存在快照里可整本恢复。

## 文档

- [产品宣传文档](docs/PROMOTION.md) —— 面向业务与决策者：解决什么问题、凭什么敢用
- [项目说明手册](docs/MANUAL.md) —— **使用手册**：每个工作区怎么操作、交付前检查清单、常见问题
- [扩展路线图](docs/ROADMAP.md) —— 情报底座与三个智能体（采购信息 / 竞争对手 / 机会发现）的设想与红线
- [架构设计](docs/ARCHITECTURE.md)
- [私有化部署](docs/DEPLOY.md)
- [真实文件验收测试方案](docs/ACCEPTANCE_TEST.md) —— **投产前必读**
- [验收模拟数据集](acceptance/README.md) —— 可重复生成的样本 + 自动比对脚本
- [代码导航 Code Wiki](CODE_WIKI.md)

## 投产前的必要提醒

仓库里的自动化测试（`backend/scripts/smoke_test.py`）跑在 Mock 模型上，只验证**工程链路通不通**，
不验证**抽取与生成效果好不好**。真实模型接进来后，必须按
[真实文件验收测试方案](docs/ACCEPTANCE_TEST.md) 用真实招标文件做一次验收，
其中三条一票否决项（事实性编造、星号项召回率 < 90%、解析丢失未告警）任一触发即不可投产。
