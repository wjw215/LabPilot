# LabPilot

面向高校实验室的采购与报销助手。在对话里查制度、比商品、核对凭证、导出报销材料，在工作台查看每笔经费的进度。

接入 **ShopSimulator 淘宝商品快照** 后，可在 **160,218 个 SKU** 中按规格和预算选品，放大查看商品图，跳转淘宝原页核对。采购助手还能从用户主动评价的推荐中提炼通用经验，在相似任务中复用。

[快速开始](#快速开始) · [商品检索](#商品检索) · [记忆自进化](#记忆自进化) · [检索评测](#检索评测) · [试一次报销](#试一次报销) · [多人部署](docs/Server.md)

![LabPilot 新对话，可查制度、选商品、核对材料或找发票](docs/screenshots/welcome.png)

## 运行截图

本节截图来自个人版，使用合成商品、虚构制度和示例凭证。[淘宝商品卡片](#商品检索)见下文。

| 制度查询 | 商品比选 |
| :--- | :--- |
| 两台显示器合计 3,200 元，按示例制度需要几家报价？展开引用可核对原文、页码和适用日期。 | 比较两款耳机的续航和参考价。选中意向商品后，实际购买并确认登记才会建档。 |
| [![显示器采购的比价要求及引用条款](docs/screenshots/policy.png)](docs/screenshots/policy.png) | [![两款蓝牙耳机的参数对比及意向商品](docs/screenshots/comparison.png)](docs/screenshots/comparison.png) |
| **凭证核验与导出** | **工作台** |
| 订单、支付和发票均为 159 元。核对订单号和实付金额后，可下载材料包。 | 沿进度条查看已购、材料、核验和到账四个阶段。需要补件时，回到原对话上传即可。 |
| [![无线鼠标的三份凭证、核验金额和材料包下载入口](docs/screenshots/receipts.png)](docs/screenshots/receipts.png) | [![工作台按进行中和已完成分组展示报销进度](docs/screenshots/workbench.png)](docs/screenshots/workbench.png) |

## 快速开始

推荐 Python 3.11、Node.js 20 或更新版本。先在本机配置环境变量 `DEEPSEEK_API_KEY`，对话会调用 DeepSeek。也支持读取 `~/.zshrc` 或 `~/.bashrc` 中的字面量赋值。请勿将密钥写入仓库。

在项目根目录执行以下命令。[requirements.txt](requirements.txt) 包含个人版、检索、多人版和测试所需的 Python 依赖。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
./app.command
```

网页默认打开 [http://127.0.0.1:8212/](http://127.0.0.1:8212/)。首次体验可用 `./app.command --root "$(mktemp -d)"` 启动独立工作区，避免把示例写入个人台账。

### 启动入口

安装完成后，在 macOS 上可双击对应脚本，也可在终端运行。

| 命令 | 用途 |
| --- | --- |
| [`./app.command`](app.command) | 启动个人版网页，默认使用 `data/local`。 |
| [`./local.command`](local.command) | 在[终端](docs/Local-CLI.md)中对话，默认与网页共用同一份本地数据。 |
| [`./eval.command`](eval.command) | 默认评测商品检索、制度查询和报销核验。加 `--ablation` 运行[检索消融实验](evals/README.md)。 |

首次启动可直接使用合成商品和虚构示例制度。要检索淘宝历史商品，请按[商品库安装指南](docs/ShopSimulator.md#安装与切换)导入快照并重启。学校资料的安装和切换见[使用指南](docs/Local.md)。

### 实验室多人使用

请按[服务器部署与账号管理](docs/Server.md)配置账号，使用 `python -m labpilot.server` 入口。每个账号独立保存会话、订单、凭证和导出包，默认全站 8 个并发任务、每人 2 个，可开启 Redis 租约。个人版仅供本机使用，请勿直接对外开放。

## 商品检索

> 帮我找一款绿联 50740 单盘 USB 硬盘底座，预算 100 元。

同一个商品页里，首个规格是 179 元的双盘款。助手按型号和预算找到**单盘 USB 款，历史参考价 99 元**。点缩略图可放大，点「淘宝查看」可在新标签页打开[这款底座的淘宝原页](https://item.taobao.com/item.htm?id=717980338959&skuId=5006729564237)。点「选这款」只记录采购意向。

![绿联单盘 USB 硬盘底座的规格图、99 元参考价、淘宝查看入口和推荐反馈按钮](docs/screenshots/recommendation-feedback.png)

[ShopSimulator Fine](https://github.com/ShopAgent-Team/ShopSimulator/tree/main/shop_env/data) 收录的是 **2025 年 6 月的历史数据**。LabPilot 跳过无法确定组合价格的多维规格商品，导入了 17,179 款商品、160,218 个有效规格，其中 136,680 个规格带有图片地址。规格图缺失或加载失败时，卡片会尝试显示商品主图。商品可能已下架，购买前请在淘宝核对规格、现价、库存和开票条件。

已安装旧版快照的用户可以[单独补充图片地址](docs/ShopSimulator.md#商品图片与淘宝原页)，无需重建向量索引。

1. **按规格建库**。SQLite 保存商品、店铺、规格与价格。每个 SKU 的标题、末级类目和规格由 BGE 生成独立向量，写入本地 Qdrant。
2. **双路召回**。BM25 匹配型号和关键词，向量检索补充语义相关的候选。筛选预算和可核实的规格条件后，用 RRF 融合两路结果。
3. **精排与展示**。Cross-Encoder 对候选规格精排，同一商品保留排名最高的合规规格，默认展示前五款。指定商品号或 SKU 时直接查库。

[下载快照和构建索引](docs/ShopSimulator.md#安装与切换) · [SKU 检索实现](labpilot/local/sku_retrieval.py) · [融合与精排](labpilot/globex/catalog_search.py)

## 记忆自进化

推荐列表下方的「此次商品推荐是否准确？」可跳过，点 👍 或 👎 表达对整份列表的评价，再点一次即可撤回。购买、选择或跳过都不会触发反思。

例如，用户想买 100 个离心管，助手却把 10 个装的单包价当成总价。遇到这类有证据的错误，助手可以学会**先按每包数量算出需要几包，再用整单价格核对预算**。以后采购移液吸头或整箱手套时，也可以检索到这条经验。

- **反思与审核**。参考 [ReasoningBank](https://github.com/google-research/reasoning-bank)，DeepSeek 结合反馈、本轮需求、检索参数、候选商品和答复，归纳最多三条经验。系统核对引用的商品信息，再由模型审核可迁移性。证据不足时可以不写入。
- **检索与复用**。本地 BGE 将经验标题和典型问法向量化。采购助手从独立的 Qdrant 集合 `reasoning_memory` 中检索一条足够相关的经验，辅助澄清需求、构造检索词和核对结果。经验不会直接改写价格或重排商品卡片。
- **共享与撤回**。通用经验在同一工作区或多人服务内共享，个人偏好单独管理。改选或撤回会移除该次反馈的贡献，失去全部来源的经验停止复用。

反馈时，系统会过滤常见敏感信息，随后可能额外调用 DeepSeek 两次。请勿输入密钥或敏感个人信息。[查看经验提取与审核](labpilot/local/experience.py) · [向量检索](labpilot/local/memory_index.py) · [用临时工作区复现示例](docs/ShopSimulator.md#独立体验)

## 检索评测

在同一批 [58 条离线查询](evals/fixtures/shopsim_keywords.json)中，每条查询对应一个标注商品。下表按最终展示的前五款商品计算，最后一列还要求命中标注规格。

| 检索方式 | 目标商品 Recall@5 | MRR@5 | NDCG@5 | 商品与规格同时命中 |
| --- | ---: | ---: | ---: | ---: |
| 商品级关键词检索后选规格 | 67.24%（39/58） | 0.5009 | 0.5430 | 28/58 |
| 按 SKU 检索 · BM25 | 74.14%（43/58） | 0.5287 | 0.5832 | 31/58 |
| 按 SKU 检索 · BM25 + BGE + RRF + 精排 | **75.86%（44/58）** | **0.5537** | **0.6056** | **32/58** |

混合检索比商品级关键词基线多命中 5 条，比按 SKU 检索的 BM25 多命中 1 条。该实验固定检索词与预算，未给其他可替代商品标注相关性，也未测量用户满意度或记忆自进化的收益。

[快照评测与复现命令](docs/ShopSimulator.md#验证) · [评测脚本](evals/shopsim.py) · [历史综合评测报告](docs/evaluation/LabPilot-Eval-v2.md)

## 试一次报销

1. 新建对话，上传 [三份示例凭证](examples/local)，说「帮我看看还缺什么」。系统核对订单号、支付与发票金额，材料齐全时也不会自行打包。
2. 核对确认单并点「确认写入」建档，再说「帮我导出」。核验通过后网页下载 ZIP，内含按类型归档的原件、报销明细.xlsx、清单.json。若浏览器拦截下载，可点「下载材料包」重试。终端也支持 `/export`。
3. 更正金额、补交或解除关联后，再次要求导出会重新核验。内容未变时复用已校验的材料包，内容变化时保留旧副本并生成新包。

单机版只在本机整理材料，不办理真实下单、付款、财务提交或银行查询。邮箱仅通过授权的 IMAP 文件夹预览，确认后才导入选中的附件。默认在本地解析附件。可选的外部视觉补识需要逐份勾选同意，届时会发送未脱敏票面。对话和必要的业务摘要会发送到 DeepSeek，启用 Langfuse 时另行发送追踪元数据。请妥善保管未加密的本地数据与下载文件。

## 双 Agent 与独立对话

首页只读展示本人已建档事项的进度。通过侧栏新建或打开对话，询价、比价、选择商品均不建档。首次打开旧数据库会先创建 SQLite 备份。详见[迁移、邮箱和视觉识别设置](docs/Local.md)。

会话沿用当前助手。两个 Agent 共享制度和事项查询，按角色隔离写入权限、近期对话、摘要与工具缓存。跨角色办理时通过 Handoff 交接已完成步骤、剩余目标及适用的事项编号，按需读取已确认的业务事实。独立的只读查询可以并行，一段对话串行办理一笔业务。需要同时写两笔时，打开两个不同的对话。

## 代码与验证

- [Agent 运行时](labpilot/local/orchestration.py) 使用独立的采购与报销 Agent，按事项沿用当前 Agent，业务变化时通过 handoff 移交。独立查询可并行，写操作按角色授权。
- [业务状态](labpilot/local/store.py) 通过 SQLite 保存 Case、凭证引用、会话和核验进度。[材料包](labpilot/local/package.py) 在明确要求导出时核验来源与金额。
- [网页前端](web/src/Local.tsx) 使用 React 和 TypeScript。[界面设计](docs/Frontend.md) 介绍工作台的进度节点与状态含义。
- [评测](evals/README.md) 结合规则断言和模型评分，详见[历史评测报告](docs/evaluation/LabPilot-Eval-v2.md)。

```sh
.venv/bin/python -m pytest -q
# 在一个终端启动临时工作区，使用模拟回复
.venv/bin/python -m tests.local_ui_server
# 在另一个终端执行
npm --prefix web test
```

[终端使用](docs/Local-CLI.md) · [学校资料](docs/ECNU.md) · [Langfuse 与回答评测](docs/Tracing.md) · [错误报价案例](docs/BadCase-Harness.md)

本项目沿用 Globex 的合成商品库、检索评测问题和商品检索核心实现，报销交互参考 [BizTrip-Agent](https://github.com/Hao-Miracle/BizTrip-Agent)。提交问题时请使用合成样例复现，避免附上真实发票、邮件、账户信息、密钥或个人数据库。
