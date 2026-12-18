# 本地淘宝商品快照与搜索经验

## 安装与切换

按 [README 快速开始](../README.md#快速开始)安装依赖，停止正在使用商品库的服务，在仓库根目录执行以下命令。需要 SQLite 支持 FTS5。脚本校验压缩包的 SHA-256，在临时目录完成建库后替换 `data/shopsim/catalog.sqlite3`。本地实测商品库约 40 MB，SKU 词项索引约 29 MB，向量集合约 800 MB，分批向量缓存约 314 MB。原始压缩包和数据库均不纳入 Git。

```sh
source .venv/bin/activate
mkdir -p .build/shopsim
curl -fL 'https://raw.githubusercontent.com/ShopAgent-Team/ShopSimulator/main/shop_env/data/fine_items_eval_train_all.json.gz' -o .build/shopsim/fine.json.gz
python -m labpilot.local.shopsim .build/shopsim/fine.json.gz
```

此时可以用 `./app.command` 体验关键词检索。要启用混合检索、精排和经验召回，需要本地 BGE 与重排模型。已有模型缓存时，将 `LAB_MODEL_CACHE` 指向包含两个 `models--` 子目录的缓存根目录，跳过下载。

没有缓存时，在同一终端运行以下命令，从 Hugging Face 下载本次评测所用版本。下载的文件保存在 Git 忽略的 `data/` 下。

```sh
export LAB_MODEL_CACHE="$PWD/data/retrieval-models"
python - <<'PY'
import os
from huggingface_hub import snapshot_download

cache = os.environ["LAB_MODEL_CACHE"]
snapshot_download("Qdrant/bge-small-zh-v1.5", cache_dir=cache,
                  revision="46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59",
                  allow_patterns=["model_optimized.onnx", "config.json", "tokenizer.json",
                                  "tokenizer_config.json", "special_tokens_map.json"])
snapshot_download("Xenova/bge-reranker-base", cache_dir=cache,
                  revision="280bcc27a84e0b898c251e06fddb25171bd9b101",
                  allow_patterns=["onnx/model_int8.onnx", "tokenizer.json"])
PY
```

构建 SKU 索引后再启动服务。以后换终端启动或运行评测时，需重新设置同一个 `LAB_MODEL_CACHE`。

```sh
python -m labpilot.local.sku_index --workers 3
./app.command
```

个人网页、终端和多人服务在下次启动时识别本地库。未安装时自动使用合成目录。指定 `--catalog examples/catalog-v3.jsonl` 可切回合成数据。某次检索找不到商品时不会跨库补齐。现有合成评测保留原来的数据和检索方式。合成目录如需启用混合召回，需同时设置 `LAB_MODEL_CACHE` 与 `HYBRID_RECALL_ENABLED=1`。首次使用本地模型时，合成目录也可能需要等待建索引。

数据来自 [ShopSimulator Fine](https://github.com/ShopAgent-Team/ShopSimulator/tree/main/shop_env/data)，采集时间见[论文第 2.2 节](https://arxiv.org/pdf/2601.18225)。这是 2025 年 6 月的淘宝历史快照。商品标题、店名、类目和价格可能过时或有误，不能据此确认库存、开票、实付或配送。仓库只提供本地转换脚本。使用或再分发数据前请核对上游授权。

| 处理阶段 | 数量 | 处理方式 |
| --- | ---: | --- |
| 原始商品 | 23,421 | 使用 Fine 合并文件，不导入任务指令或模拟用户画像 |
| 多个规格维度 | 6,232 | 跳过，独立的颜色和尺码列表无法证明组合存在 |
| 单维但没有有效选项 | 10 | 跳过，不能将零价当作免费 |
| 入库商品 | 17,179 | 每件至少有一个标为可用、价格为正且标识与规格齐全的选项 |
| 入库规格 | 160,218 | 存储规格标识和人民币分值 |

## 商品图片与淘宝原页

首次导入时，脚本会同时生成 `data/shopsim/catalog.images.sqlite3`。已经装过旧版商品库的用户可以在项目根目录运行以下命令，重新构建网页并重启服务。若已删除压缩包，先用[安装步骤](#安装与切换)中的 `curl` 命令重新下载。

```sh
.venv/bin/python -m labpilot.local.shopsim .build/shopsim/fine.json.gz --images-only
npm --prefix web run build
./app.command
```

图片库约 22 MB，只保存 17,179 条商品主图地址和 136,680 条规格图地址。补图不会改写商品库或触发 Qdrant 重新建索引。地址条数按商品和规格统计，多个规格可能使用同一张图。

| 手机上的推荐卡片 | 点击缩略图后 |
| --- | --- |
| <img src="screenshots/taobao-mobile.png" width="320" alt="手机推荐卡片，价格、淘宝查看与选这款分开显示"> | <img src="screenshots/taobao-preview.png" width="340" alt="单盘 USB 款大图和规格说明"> |

- 推荐、对比和意向卡片优先加载当前 SKU 的 160 × 160 缩略图。缺图或加载失败时尝试商品主图，主图也不可用时显示「暂无图片」。主图可能展示其他规格，选购时请核对文字说明。
- 「淘宝查看」使用快照中的商品号和 SKU 号生成[淘宝商品链接](https://item.taobao.com/item.htm?id=717980338959&skuId=5006729564237)。没有图片库时链接仍可用。淘宝可能要求登录、变更商品或忽略预选规格。合成商品没有淘宝入口。
- 缩略图按需加载，点开预览时才请求大图。浏览器直接访问 `img.alicdn.com` 或 `cbu01.alicdn.com`，不发送来源页地址，图片服务仍能看到访问者的 IP 和请求的图片路径。图片和原页链接仅用于网页展示，不随商品检索结果发给对话或反思模型。

## 每个 SKU 如何检索

一个商品可以有多个 SKU，每个 SKU 对应一个具体规格。商品号用于同款去重，SKU 号用于检索、展示和登记。给定商品号或 SKU 号时直接查 SQLite，指定的 SKU 超出预算时不会换成别的规格。

1. [构建索引](../labpilot/local/sku_index.py)。设置 `LAB_MODEL_CACHE` 为项目已有 BGE 与精排模型缓存路径。标题、末级类目和该 SKU 的规格一起输入 BGE-small-zh-v1.5。每条 512 维向量使用由 SKU 确定的 UUID。集合名绑定商品库和模型版本，默认位于 `data/globex-products/qdrant`，支持 `LAB_PRODUCT_INDEX`。不会清空其他集合。中断后重跑可复用已生成的向量分片。
2. [双路召回](../labpilot/local/sku_retrieval.py)。SQLite FTS5 按 SKU 建 BM25 词项索引，Qdrant 按余弦相似度召回 SKU。每路默认读取 256 个候选，为价格、型号和规格过滤留出空间。商品事实、报价来自同一个 SQLite 快照。多个规格共享一个标题，标题中的所有参数不一定都适用于当前规格。
3. [共用 Globex 排序](../labpilot/globex/catalog_search.py)。每路过滤后默认最多取 `max(RECALL_CANDIDATES, 4 × top_k)` 条，默认候选深度 32。按 SKU 做 RRF，权重使用 `HYBRID_LEXICAL_WEIGHT` 和 `HYBRID_VECTOR_WEIGHT`。Cross-Encoder 对两路合并的具体规格精排，然后按父商品去重，默认展示前五个商品各自排名最高的规格。淘宝库默认启用双路，原合成目录仍按 `HYBRID_RECALL_ENABLED` 配置。
4. 核查运行记录中的 `recall_strategy`、`vector_available` 和 `rerank_applied`。完整链路为 `hybrid_rerank`。向量缺失、目录锁冲突或集合不完整时降级为 BM25，有精排模型时显示 `bm25_rerank`。精排单独失败时保留 RRF 顺序。嵌入式 Qdrant 启动时载入本地集合，常驻工作线程复用连接。首次查询会较慢，大规模部署应考虑独立服务。
5. 例子可用「绿联 50740 硬盘盒，预算 100 元」。商品 `P717980338959` 首个规格 179 元，单盘 USB 规格 99 元。明确指定双盘时，同一商品在此预算内无可选规格。配送和材质条件缺少可靠字段，工具会提示无法核实。查询中的预算应单独传入 `max_yuan`。

## 搜索经验如何更新

[ReasoningBank 原论文第 3.2 节与附录 A](https://arxiv.org/pdf/2509.25140)用历史任务检索和成功、失败轨迹提取经验。LabPilot 采用用户给出的结果信号，复盘单次推荐。个人版按工作区共享，多人版按服务根目录共享。

1. **明确反馈**。在一份推荐列表下点击 👍 或 👎。再次点击撤回，改选会替换原反馈。跳过、选择商品和登记采购均不会触发反思。服务端从该账号、该会话的存档中读取对应的推荐，浏览器不能上传经验内容。
2. **提取经验**。后台对本轮需求、检索词、预算、部分筛选参数、最多五个候选和最终答复做截断与常见敏感字段过滤。DeepSeek 结合整组评价，归纳零至三条经验，包括标题、描述适用需求的典型问法和具体做法。没有预设策略列表。例如对整包定价的商品，先换算满足需求的包数，再核对总价。点踩不能证明用户的具体理由。
3. **审核**。每条建议须引用候选标题或规格的原文片段，输出需符合结构、隐私和安全检查。有候选经验时再次调用 DeepSeek 审核证据、通用性和重复情况。一次反馈最多触发两次逻辑调用。允许放弃写入，当次通过的经验即可复用。审核有误判风险，不要在消息中提交敏感内容。
4. **检索**。本地 BGE 对典型问法和标题生成 512 维向量。采购助手按当前请求查询独立的 Qdrant 集合 `reasoning_memory`。余弦相似度达到 0.53 时最多取一条作为上下文参考，可用于需求澄清、检索词构造、结果核对和答复。该阈值来自少量中文样例。精确商品编号请求绕开经验检索。经验不能改写工具权限、商品报价、预算和列表顺序。个人偏好仍由 `prefs` 单独管理。
5. **存储与撤回**。账号自己的 `local.sqlite3` 保存对话和按钮状态。共享 `experience.sqlite3` 保存随机事件号、版本、处理状态和通过审核的通用经验，不保存反思输入、候选原文证据或用户标识。按规范化经验正文去重，同一经验可以有多条反馈来源。改选或撤回即移除对应来源，最后一条来源消失时停止复用。旧版本的反思任务无法覆盖新投票。原有三类策略的历史票不自动迁移或发往外部。
6. **容错**。`experience.qdrant` 与商品向量目录分开。向量只带关联 ID，检索时回查有效经验。模型缓存沿用 `LAB_MODEL_CACHE`。向量写入失败时保留待同步记录，后续检索或反馈时重试，索引缺失可从经验正文重建。反思接口故障不影响原推荐和反馈状态。反思任务在服务进程内执行，关机中断不会自动重跑。

### 独立体验

在已安装本地 BGE 模型的环境运行。两种模式均使用虚构商品和临时工作区，不会写入日常采购记忆。

```sh
# 离线复现两组已保存的模型输出，检查另一个账号收到的采购上下文和撤回结果
python -m evals.experience
# 可选，使用已配置的 DeepSeek 重新提取和审核，结果随模型生成而变化
python -m evals.experience --live
```

两组样例都从一次错误报价出发。虚构请求需要 100 个离心管，推荐却把 10 个装的单包价格当成整单价格。调整后的索引在离心管、移液吸头、整箱手套三种请求中召回包装核算经验，显示器、报销、硬盘和显微镜四种请求未召回。这七个问题参与了参数选择，只验证经验可写入、可检索、可撤回。没有据此证明推荐准确率提升。

## 验证

```sh
python -m pytest -q -rs tests/test_shopsim_experience.py
python -m evals.shopsim .build/shopsim/fine.json.gz
```

评测在完整商品库中复用 58 条事先整理的工具关键词与预算。每题对应 Fine 合并文件中筛选 `tag=eval` 后的零基序号。按原商品 ID 计算命中，联合命中还要匹配原规格文本。默认要求全程使用混合召回与精排，结果放在 `evals/runs/shopsim.json`。可用 `--allow-degraded` 排查降级，或用 `--bank` 指定隔离的实验经验库统计检索到的经验条数。固定查询回放不调用采购助手，经验不会直接调整商品排序。评测前关闭占用同一嵌入式 Qdrant 的应用。该组查询由人工提炼，未模拟真实用户偏好或端到端聊天。

### 本地回放结果

2026-12-18，在同一批 58 条[人工提炼的工具参数](../evals/fixtures/shopsim_keywords.json)上回放。前两列命中按目标商品 ID 计算，联合命中还要求规格文本相同。未命中原商品的替代品没有额外标注。这组测试衡量检索表现，不能代表实际用户满意度。

| 检索方式 | 商品第 1 | 商品前 5 | 商品与规格前 5 | 空列表 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原商品级 FTS5 加规格选择 | 24 | 39 | 28 | 6 | 0.5009 |
| 独立 SKU 的 BM25 | 21 | 43 | 31 | 0 | 0.5287 |
| 独立 SKU 的混合召回与精排 | 24 | 44 | 32 | 0 | 0.5537 |

混合链路在 24 条有明确预算上限的查询中共返回 115 条商品，均未超预算。与旧版逐题比较，商品前五新增命中 8 条、丢失 3 条。商品与规格联合前五新增命中 8 条、丢失 4 条。首次调用约 10.13 秒，之后 57 次的 P50 为 1.20 秒，P95 为 1.50 秒。耗时包含本地模型，不包含对话模型。首条结果的命中率仍有改进空间。
