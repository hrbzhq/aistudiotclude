# Code Wiki — AI Studio 项目

## 1. 项目概述

| 属性 | 说明 |
|------|------|
| **项目名称** | aistudiotclude |
| **项目来源** | [Google AI Studio](https://aistudio.google.com/apps) |
| **远程仓库** | https://github.com/hrbzhq/aistudiotclude |
| **当前版本** | Initial Commit |
| **最后更新** | 2026-08-18 |

### 1.1 项目简介

本项目是一个基于 **Google AI Studio** 构建的 AI 应用项目。AI Studio 是 Google 提供的一站式平台，旨在帮助开发者以最快的速度将 Prompt 转化为基于 Gemini 模型的生产级应用。

当前仓库处于项目初始化阶段，包含 AI Studio 生成的初始模板结构。

---

## 2. 项目架构

### 2.1 技术栈

| 类别 | 技术 | 说明 |
|------|------|------|
| **AI 模型** | Google Gemini | 通过 AI Studio 平台访问 |
| **开发平台** | AI Studio | Prompt 到生产的一体化平台 |
| **版本控制** | Git | 远程托管于 GitHub |

### 2.2 目录结构

```
aistudiotclude/
├── README.md              # 项目说明文件（AI Studio 模板页面）
├── .git/                  # Git 版本控制目录
│   ├── HEAD              # 当前分支指向
│   ├── config            # Git 配置
│   └── refs/             # 引用（分支、标签）
└── (待扩展源码目录)       # AI Studio 应用生成的代码
```

> **注意**：当前仓库仅包含 AI Studio 的初始模板。完整的 AI Studio 应用通常会在后续生成以下结构：
> - `src/` — 应用源代码
> - `config/` — 配置文件
> - `prompts/` — Prompt 模板
> - `tests/` — 测试代码

### 2.3 架构图（预期）

```
┌─────────────────────────────────────────────┐
│              AI Studio Application          │
├─────────────────────────────────────────────┤
│  ┌───────────┐  ┌───────────┐  ┌─────────┐ │
│  │  Prompt   │  │  Config   │  │  Tests  │ │
│  │  Modules  │  │  Modules  │  │ Suite   │ │
│  └───────────┘  └───────────┘  └─────────┘ │
├─────────────────────────────────────────────┤
│           AI Studio Runtime Layer           │
├─────────────────────────────────────────────┤
│         Google Gemini Model Access          │
└─────────────────────────────────────────────┘
```

---

## 3. 主要模块与职责

### 3.1 当前模块

| 模块 | 路径 | 职责 |
|------|------|------|
| **项目入口** | [README.md](file:///workspace/README.md) | 项目介绍、AI Studio 品牌展示、快速入门链接 |
| **版本控制** | `.git/` | 管理代码变更、分支管理 |

### 3.2 预期模块（AI Studio 标准结构）

| 模块 | 路径 | 职责 |
|------|------|------|
| **主应用** | `src/main.*` | 应用入口点，初始化 AI 模型和服务 |
| **Prompt 处理** | `src/prompts/` | 管理 Prompt 模板、变量注入、格式化 |
| **模型调用** | `src/models/` | 封装 Gemini API 调用、响应处理 |
| **配置管理** | `src/config/` | 管理 API Key、模型参数、环境配置 |
| **工具函数** | `src/utils/` | 通用辅助函数、日志记录、错误处理 |

---

## 4. 关键类与函数

> **当前状态**：项目尚未生成源代码文件。以下为 AI Studio 应用中常见的关键组件说明。

### 4.1 核心类（预期）

| 类名 | 职责 | 所在模块 |
|------|------|----------|
| `AIController` | 控制器入口，接收请求并调度 AI 任务 | `src/main.*` |
| `PromptEngine` | Prompt 模板渲染与变量注入引擎 | `src/prompts/` |
| `ModelClient` | Gemini 模型 API 客户端封装 | `src/models/` |
| `ConfigManager` | 配置集中管理，支持环境变量覆盖 | `src/config/` |

### 4.2 关键函数（预期）

| 函数名 | 功能描述 | 参数 | 返回值 |
|--------|----------|------|--------|
| `generateResponse()` | 发送 Prompt 获取 AI 响应 | `prompt: string`, `config: ModelConfig` | `Promise<AIResponse>` |
| `renderPrompt()` | 渲染 Prompt 模板 | `template: string`, `variables: object` | `string` |
| `initModel()` | 初始化 AI 模型连接 | `apiKey: string`, `modelId: string` | `ModelInstance` |

---

## 5. 依赖关系

### 5.1 外部依赖

| 依赖 | 类型 | 说明 |
|------|------|------|
| **Google AI Studio** | 平台依赖 | 核心开发平台，提供模型访问和部署能力 |
| **Gemini API** | 服务依赖 | Google 大语言模型 API |
| **Git** | 工具依赖 | 版本控制 |

### 5.2 模块依赖图（预期）

```
main.* ────> models/* ────> Google Gemini API
  │              ▲
  │              │
  └──> prompts/* ──┘
  │
  └──> config/*
  │
  └──> utils/*
```

---

## 6. 项目运行方式

### 6.1 前置条件

1. **AI Studio 账户**：访问 [https://aistudio.google.com](https://aistudio.google.com) 注册账户
2. **API Key**：从 AI Studio 获取 API 密钥
3. **Git**：安装 Git 用于版本控制
4. **运行环境**：根据 AI Studio 生成的项目类型（通常为 Node.js/Python）配置对应环境

### 6.2 快速开始

```bash
# 1. 克隆项目
git clone https://github.com/hrbzhq/aistudiotclude.git
cd aistudiotclude

# 2. 配置 API Key（在项目根目录创建 .env 文件）
echo "GOOGLE_API_KEY=your_api_key_here" > .env

# 3. 按照 AI Studio 生成的 README 指引运行项目
#    通常会包含以下命令之一：
#    npm install && npm start        # Node.js 项目
#    pip install -r requirements.txt  # Python 项目
```

### 6.3 开发工作流

```
┌────────────┐    ┌────────────┐    ┌────────────┐    ┌────────────┐
│  AI Studio │───>│   Code     │───>│   Local    │───>│  Production│
│  Prompt    │    │  Generate  │    │   Test     │    │  Deploy    │
│  Design    │    │            │    │            │    │            │
└────────────┘    └────────────┘    └────────────┘    └────────────┘
```

1. **设计 Prompt**：在 AI Studio 平台上设计和调试 Prompt
2. **生成代码**：AI Studio 将 Prompt 转化为可部署的代码
3. **本地测试**：克隆代码到本地进行开发和测试
4. **部署上线**：将应用部署到生产环境

---

## 7. 配置说明

### 7.1 环境变量

| 变量名 | 必填 | 说明 |
|--------|------|------|
| `GOOGLE_API_KEY` | 是 | Google AI API 密钥 |
| `MODEL_NAME` | 否 | 使用的模型名称（默认：`gemini-pro`） |
| `MAX_TOKENS` | 否 | 最大 Token 数限制 |
| `TEMPERATURE` | 否 | 模型温度参数（0.0 - 1.0） |

### 7.2 配置文件

AI Studio 项目通常支持以下配置文件格式：

- `.env` — 环境变量
- `config.yaml` / `config.json` — 应用配置
- `prompts.yaml` — Prompt 模板配置

---

## 8. 开发指南

### 8.1 代码规范

- 遵循 AI Studio 生成代码的默认风格
- 使用 Git 进行版本控制，建议采用 Feature Branch Workflow
- 编写清晰的 Prompt 模板和注释

### 8.2 常见操作

| 操作 | 描述 |
|------|------|
| **添加新 Prompt** | 在 `prompts/` 目录新增模板文件 |
| **切换模型** | 修改配置中的 `MODEL_NAME` |
| **调整参数** | 修改 `TEMPERATURE`、`MAX_TOKENS` 等环境变量 |

---

## 9. 项目状态

### 9.1 当前状态

```
[████████░░░░░░░░░░] 20% - 项目初始化
```

- ✅ 仓库创建
- ✅ AI Studio 模板初始化
- ⏳ 源码生成
- ⏳ 功能开发
- ⏳ 测试与部署

### 9.2 变更日志

| 版本 | 日期 | 变更内容 |
|------|------|----------|
| v0.1.0 | 2026-08-18 | 初始提交，创建 AI Studio 模板项目 |

---

## 10. 参考链接

| 链接 | 说明 |
|------|------|
| [AI Studio 官网](https://aistudio.google.com) | Google AI Studio 主入口 |
| [AI Studio 应用构建](https://aistudio.google.com/apps) | 开始构建你的 AI 应用 |
| [Gemini API 文档](https://ai.google.dev/docs) | Google AI API 官方文档 |
| [项目仓库](https://github.com/hrbzhq/aistudiotclude) | GitHub 远程仓库 |

---

*文档生成时间：2026-08-18*
*本文档将随着项目代码的迭代而持续更新*