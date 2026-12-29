# 私有化部署指南

## 一、环境要求

| 项目 | 最低 | 推荐 |
|------|------|------|
| CPU | 8 核 | 16 核 |
| 内存（应用侧） | 4 GB | 8 GB |
| 磁盘 | 50 GB | 500 GB（存历史标书与导出件） |
| Python | 3.10 | 3.12 |
| GPU（模型侧，单卡） | 24 GB 显存跑 32B 量化 | 2×48 GB 跑 32B FP16 |

模型服务与本应用**分离部署**。应用本身不吃 GPU。

## 二、第一步：准备内网模型服务

应用只依赖 OpenAI 兼容协议的两个端点：`POST /v1/chat/completions` 与 `POST /v1/embeddings`。
以下任一都满足：

### 方案 A：vLLM（推荐，吞吐最高）

```bash
# 生成模型
python -m vllm.entrypoints.openai.api_server \
  --model Qwen/Qwen3-32B-Instruct \
  --served-model-name qwen3-32b-instruct \
  --port 8000 --max-model-len 32768 \
  --tensor-parallel-size 2

# 向量模型可用独立进程
python -m vllm.entrypoints.openai.api_server \
  --model BAAI/bge-m3 --task embed \
  --served-model-name bge-m3 --port 8001
```

> vLLM 一个实例只服务一种任务类型，chat 与 embed 建议分两个端口。
> 若只有一个服务地址，也可用 Xinference 在同一入口同时提供两类模型。

### 方案 B：Ollama（部署最快，适合试用）

```bash
ollama pull qwen2.5:32b
ollama pull bge-m3
# OpenAI 兼容入口：http://127.0.0.1:11434/v1
```

### 方案 C：Xinference（统一入口，管理界面友好）

```bash
xinference launch --model-name qwen2.5-instruct --size-in-billions 32
xinference launch --model-name bge-m3 --model-type embedding
# 入口：http://127.0.0.1:9997/v1
```

### 验证模型服务

```bash
curl http://10.0.0.10:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen3-32b-instruct","messages":[{"role":"user","content":"回复 OK"}]}'

curl http://10.0.0.10:8001/v1/embeddings \
  -H "Content-Type: application/json" \
  -d '{"model":"bge-m3","input":["测试"]}'
```

两个都返回正常 JSON 才能继续。

### 扫描件 OCR 的模型/依赖准备

招投标行业的招标文件大量是扫描件，OCR 基本是必配项。两种方案任选其一：

**方案 1：本地 PaddleOCR（推荐，免费、不占 GPU、中文精度好）**

```bash
pip install -r backend/requirements-ocr.txt
# 首次运行会自动下载约 20MB 检测/识别模型，需要能访问外网
# 无外网时：手动下载模型并放到 ~/.paddleocr/ 下，或用 PADDLEOCR_HOME 指定目录
```

**方案 2：内网视觉模型（零额外依赖，复用已有网关）**

在模型服务上再部署一个多模态模型（Qwen2.5-VL-7B 显存约 20GB，32B 需 4 卡以上）：

```bash
python -m vllm.entrypoints.openai.api_server \
  --model Qwen/Qwen2.5-VL-7B-Instruct \
  --served-model-name qwen2.5-vl-7b --port 8002 \
  --limit-mm-per-prompt image=1
```

然后 `.env` 里：

```ini
OCR_PROVIDER=vlm
OCR_VLM_MODEL=qwen2.5-vl-7b
```

两种能力对比：

| | PaddleOCR | 视觉模型 |
|---|---|---|
| 速度 | 约 1~2 秒/页 | 约 5~20 秒/页（取决于显存与量化） |
| 中文表格 | 结构还原一般 | 明显更好，能理解表头对应关系 |
| 符号保真 | 好（★▲ 基本不丢） | 偶发漏标点，需靠提示词约束 |
| 资源 | 纯 CPU 可跑 | 需要 GPU |
| 依赖 | 较重（paddlepaddle ~500MB） | 无额外依赖 |

> 建议默认用 PaddleOCR，把它作为底盘能力；对表格特别复杂的项目再切到视觉模型。

## 三、第二步：部署应用
### 方式一：直接运行（开发 / 小规模）

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt

cp backend/.env.example backend/.env
vi backend/.env          # 填写 LLM_BASE_URL / LLM_MODEL / LLM_EMBED_MODEL

cd backend
../.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

访问 `http://<服务器IP>:8080`。

### 方式二：Docker Compose（推荐生产）

```bash
cp backend/.env.example backend/.env
vi backend/.env            # 把 LLM_BASE_URL 指向模型服务

mkdir -p backend/data
docker compose up -d --build
docker compose logs -f app
```

`data/` 目录挂载到宿主机，容器重建不丢数据。

### 方式三：systemd 常驻

```ini
# /etc/systemd/system/bid-agent.service
[Unit]
Description=Bid Agent
After=network.target

[Service]
Type=simple
User=bidagent
WorkingDirectory=/opt/bid-agent/backend
Environment="PATH=/opt/bid-agent/.venv/bin"
ExecStart=/opt/bid-agent/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload && systemctl enable --now bid-agent
```

## 四、第三步：配置项说明

全部在 `backend/.env`，改完重启生效。

### 模型相关

| 变量 | 默认 | 说明 |
|------|------|------|
| `LLM_BASE_URL` | `http://127.0.0.1:9000/v1` | 模型服务地址，**必须带 `/v1`** |
| `LLM_API_KEY` | `internal-key` | 内网服务通常随便填，vLLM 默认不校验 |
| `LLM_MODEL` | `qwen3-32b-instruct` | 必须与 `--served-model-name` 一致 |
| `LLM_EMBED_MODEL` | `bge-m3` | 向量模型名 |
| `LLM_TIMEOUT` | `600` | 秒。长文档抽取耗时长，别调太小 |
| `LLM_MAX_TOKENS` | `4096` | 单次生成上限，章节写作建议 4096 以上 |
| `LLM_CONTEXT_CHARS` | `24000` | 单窗字符数，**超过模型上下文会报错** |

`LLM_CONTEXT_CHARS` 的取值要跟模型的 `max-model-len` 匹配。经验值：
32K 上下文对应约 24000 字符，16K 上下文降到 10000 字符左右（中文 1 字约 1~1.5 token）。

### 检索相关

| 变量 | 默认 | 说明 |
|------|------|------|
| `CHUNK_SIZE` | `800` | 切片字符数。技术方案类文档可调大到 1200 |
| `RETRIEVAL_TOP_K` | `6` | 每章检索素材条数，太大容易超上下文 |
| `RETRIEVAL_MIN_SCORE` | `0.25` | 相似度下限，调高更精准但可能召回不足 |

### 生成相关

| 变量 | 默认 | 说明 |
|------|------|------|
| `SECTION_DEFAULT_WORDS` | `900` | 单章目标字数。技术方案章节可单独在界面上调大 |

### 版本历史相关

| 变量 | 默认 | 说明 |
|------|------|------|
| `SECTION_VERSION_LIMIT` | `30` | 每章保留的最近版本数，超出删除最旧的。正文是纯文本，反复改写多的项目建议调到 50 |

`ProjectSnapshot`（标书整体快照）目前不设上限，重建目录前与恢复前会自动生成，
建议每季度清理一次 `project_snapshots` 表中过老的记录。

### OCR 相关

| 变量 | 默认 | 说明 |
|------|------|------|
| `OCR_PROVIDER` | `auto` | `auto`（paddle→vlm 依次回退）/ `paddle` / `vlm` / `none` |
| `OCR_MIN_CHARS_PER_PAGE` | `30` | 单页文本少于此值即判定为扫描页。电子版页眉字数很多的文档可适当调高 |
| `OCR_DPI` | `200` | 渲染扫描页的分辨率。太小识别率差，太大会变慢，200~300 合适 |
| `OCR_LANG` | `ch` | PaddleOCR 语言包，纯英文文档可改 `en` 提速 |
| `OCR_MAX_PAGES` | `300` | 需 OCR 页数上限。**超限会直接报错而不是丢页** |
| `OCR_VLM_MODEL` | 空 | 视觉模型名，留空则复用 `LLM_MODEL` |
| `OCR_VLM_TIMEOUT` | `300` | 单页视觉识别超时（秒）。高分辨率大图需要调大 |

调整建议：
- 扫描件识别率低 → 先把 `OCR_DPI` 提到 300
- 大量扫描件的项目解析太慢 → 考虑换 GPU 视觉模型，或在业务侧先把 PDF 预处理成文本版
- 确认无扫描件、想省资源 → `OCR_PROVIDER=none`，但扫描件会直接报错而非静默通过

## 五、第四步：上线验证

```bash
# 1. 健康检查（含模型连通性探测）
curl "http://127.0.0.1:8080/api/system/health?probe_model=true"
# 期望看到 chat_ok=true, embed_ok=true, embed_dim=1024

# 2. 端到端冒烟
python backend/scripts/smoke_test.py --base http://127.0.0.1:8080
```

冒烟测试会真实走一遍完整链路。注意：它会往数据库写入测试数据，
生产环境验证完后请清理 `data/`（或用独立的测试实例）。

## 六、反代与 HTTPS

内网也建议上 Nginx，方便日后接统一登录与域名。

```nginx
server {
    listen 443 ssl;
    server_name bid.company.local;

    ssl_certificate     /etc/ssl/bid.crt;
    ssl_certificate_key /etc/ssl/bid.key;

    client_max_body_size 200m;   # 招标文件可能很大，默认 1m 会 413

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 600s;   # 长任务，必须加大
        proxy_send_timeout 600s;
    }
}
```

`client_max_body_size` 和 `proxy_read_timeout` 是最容易踩的两个坑。

## 七、数据备份

全部状态在 `backend/data/`，三个子目录：

```
data/
├── app.db          SQLite：知识库索引、招标、项目、章节内容
├── uploads/        上传的原始招标文件与知识库文档
├── templates/      导出模板（default_bid.docx 为内置默认，删除后会自动重建）
└── exports/        导出的标书 .docx
```

```bash
# 每日备份（SQLite 需用 .backup 保证一致性，不能直接 cp）
sqlite3 backend/data/app.db ".backup '/backup/app-$(date +%F).db'"
tar czf /backup/uploads-$(date +%F).tar.gz backend/data/uploads/

# 恢复
systemctl stop bid-agent
cp /backup/app-2026-08-18.db backend/data/app.db
tar xzf /backup/uploads-2026-08-18.tar.gz -C backend/
systemctl start bid-agent
```

## 八、常见故障排查

| 现象 | 原因 | 处理 |
|------|------|------|
| `无法连接模型服务` | 地址错或服务未起 | 先 curl 验证；检查 `/v1` 后缀 |
| 解析报 `PDF 未提取到文本，可能是扫描件` | 无文本层 | 接 OCR 预处理后再上传 |
| `向量维度不匹配` | 换了 embedding 模型 | 必须重建知识库（删 data 重新入库） |
| 抽取漏掉星号项 | 窗口太大或模型太小 | 调小 `LLM_CONTEXT_CHARS`；换 ≥32B 模型 |
| 生成很慢 | 模型吞吐不足 | 看 vLLM 日志的 token/s；考虑加卡或换量化版 |
| 上传大文件 413 | Nginx 限制 | 调 `client_max_body_size` |
| 长任务超时 504 | Nginx 读超时 | 调 `proxy_read_timeout` |
| 导出 Word 目录无页码 | 域未更新 | 打开文档 Ctrl+A 后按 F9 |
| 上传模板报「未找到 {{ content }} 正文占位符」 | 模板缺正文锚点 | 在需要放正文处单独插入一段 `{{ content }}` |
| 导出件没有正文 | 模板里的锚点与其他文字在同一段 | `{{ content }}` 必须是**独立段落**，前后不能有别的字 |
| 目录域抓不到章节标题 | 模板缺 Heading 1/2 样式 | 系统会自动补样式；若仍异常，在模板里先应用一次「标题 1」 |
| 导出件里变量原样显示 | 变量名拼错或未定义 | 上传模板时界面会提示未知变量名，按提示改正 |
| 报「检测到 N 页扫描件，但 OCR 未启用」 | OCR 未配置 | 装 `requirements-ocr.txt` 或配 `OCR_PROVIDER=vlm` |
| OCR 提供方显示 `未启用` | paddle 未装且 vlm 不可用 | `curl /api/system/ocr` 看具体原因 |
| 扫描页识别出乱码 | DPI 太低或图片倾斜 | 提高 `OCR_DPI` 到 300；预处理纠偏 |
| OCR 后仍有页显示「未识别出文字」 | 该页可能是空白页或纯图 | 详情页橙色横幅会列出页码，人工核对原件 |
| PaddleOCR 首次运行卡住 | 在下载模型，需外网 | 配代理，或手工放模型到 `~/.paddleocr/` |
| 视觉模型 OCR 很慢 | 7B 以上模型 + 高分辨率图 | 换 7B 量化版，或降 `OCR_DPI` 到 150 |

## 九、安全加固清单

1. **不要暴露到公网**。系统无认证，仅限内网使用。
2. 需要多人使用时，先接公司统一登录（在 Nginx 层做 `auth_request`，或加 OAuth 中间件），
   并补上按项目的数据隔离。
3. `data/` 目录权限设为 `700`，仅服务账号可读 —— 里面有全部投标报价与客户合同。
4. 模型服务的 `LLM_API_KEY` 若可配置，务必设置并在 `.env` 中同步。
5. 定期清理 `data/exports/`：导出件含完整标书内容，按公司数据留存制度处理。
6. 知识库文档来自业务部门，上传前应确认不包含超出范围的敏感信息。
