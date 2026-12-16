# LabPilot 个人版评测

本模块分开看检索效果、报销核验与 Agent 的真实执行。评测使用临时 SQLite、虚构制度、合成商品和票据，不打开个人工作区、邮箱或财务系统。报销通过标准是样例材料与本地规则一致，不能据此判断学校是否会批准。

## 快速运行

在 LabPilot 根目录执行。默认运行商品、制度和报销三组，不使用云端 API。直接双击 eval.command 或不加参数运行时，如果能发现本地模型缓存，脚本会自动加上 --hybrid。显式指定其他参数时，请自行按需加上 --hybrid。

```sh
./eval.command
./eval.command --suite receipt --strict
./eval.command --suite policy --hybrid
./eval.command --suite product --only lab-04 --only lab-05
./eval.command --suite agent --hybrid
```

只有显式选择 agent 才调用 DeepSeek，使用个人版已有密钥加载方式。合成对话、工具参数与返回结果会进入模型上下文，按服务商实际用量计费。可选 --judge 通过独立 DeepSeek 请求评估回答。详见[追踪与评分说明](../docs/Tracing.md)。只想重测跨事项切换可用 `./eval.command --suite agent --only agent-switch`。上述 CLI 也可用 `python -m evals.run` 代替启动脚本。

- 默认依赖见 requirements.txt。混合检索还需 requirements-search.txt 和本地缓存 LAB_MODEL_CACHE。自动发现目录为同级 globex/.cache/retrieval-models。
- 应优先在新进程分别跑两种检索策略，避免缓存干扰。可用 --out 指定尚不存在的目录。
- 默认报告保存在 evals/runs/时间戳，report.md 用于查看，results.json 保存完整分组、指纹、用例和部分执行轨迹，badcases.jsonl 仅收录错误或未通过用例。不保存原始邮件、密钥和模型思维链。
- 基线示例先运行 `./eval.command --suite policy --out evals/runs/base`，再运行 `./eval.command --suite policy --hybrid --baseline evals/runs/base/results.json --max-drop 0.02`。数据指纹或选集不同会拒绝比较。默认比较各分组的排名指标和通过率，下降超过 0.02 触发阻断，阈值可改。
- P0 表示硬约束或数据一致性失败。ERROR 表示执行错误。两者、超限退化和全无可评分样本令命令返回非零。P1 表示召回不全或动作、提示不符，默认 REVIEW，开启 --strict 后同样阻断。SKIP 和 OBSERVE 不计入正例。判定只针对本套样本。没有批准基线时，REVIEW 不能解读为已经达到发布标准。

## Top-N 与 Top-K 对照

在项目根目录运行 `python -m evals.top_n_k`。需要本地 BGE 双模型、商品目录和已经导入的学校资料。脚本使用临时 Qdrant 索引副本，无需云端 API，不修改应用配置。详细数据见[本次实验报告](../docs/evaluation/LabPilot-Top-N-K.md)。

- 商品使用 Globex 默认分支，先固定 K=5 改变起始候选数，再固定 N=32 改变 K。记录动态扩召、池内召回、前 K 召回、精确率和检索耗时。K 改变可能影响扩召，只有能确定候选池相同时才复用排序。
- 制度使用学校资料和扩展题。按现有 BGE 排序截取不同数量的证据块，分别报告开发集和测试集的证据覆盖与正文字符数。
- 默认输出至 `evals/runs/top-n-k/`，包含逐题 `product.jsonl`、`policy.jsonl` 和汇总 `summary.json`、`report.md`。重跑会覆盖同名输出，可用 `--out` 指定新目录。
- 如已运行下方四组实验，使用 `python -m evals.top_n_k --report-only --sku-archive evals/runs/four-way/results.json` 从已有逐题结果重新生成报告，并附上固定精排分数的 SKU 回放。首次运行去掉 `--report-only`。

## 同版本四组商品排序对照

运行 `./eval.command --ablation`，也可指定 `--cache 路径` 和 `--output 结果.json`。默认覆盖 evals/runs/four-way/results.json。需要 requirements-search.txt 与本地 BGE 双模型，任一模型异常直接报错。无需云端 API。

同一条原始查询依次计算 BM25、Embedding、两路等权 RRF、在该并集上精排。每路最多取 32 个 SKU，四组都按同一批可购报价筛选，按型号去重后评前 6 条。跳过不兼容样本，空标注单独统计。取消展示层的字面匹配和分数截断，以隔离排序贡献。与应用最终展示回归分开阅读。

结果包含数据指纹、跳过原因、分组宏平均及逐条排名。candidates 每行依次为 SKU、型号、该策略原始分数，分数不可跨策略比较。pool_recall 针对截取前 6 个型号以前的完整候选池。ms 是预热后串行算法各阶段的累计用时，排除读库、公共过滤和展示，不能当作在线延迟。

## 商品链路回归

代码包内 evals/runs/hybrid 和 reference 是旧版对照组。products-final 和 products-bm25 使用相同数据重跑。retrieval-live 仅对预算检索、跨事项切换和登记购买三个场景实测 DeepSeek。合成数据不能证明线上表现。可用以下命令与旧版对照。

```sh
./eval.command --hybrid --baseline evals/runs/hybrid/results.json
./eval.command --suite product --suite policy --suite receipt --baseline evals/runs/reference/results.json
```

## 迁移和计分

| 模块 | 数据和执行 | 核查内容 |
|---|---|---|
| 商品 | Globex 的 eval/product_recall.jsonl 原样保存在 fixtures/globex.jsonl。将商品 ID 映射为同款型号，按有库存的人民币报价及预算筛可购金标。新增 fixtures/lab.jsonl 中的 16 条实验室预算样本。 | 原始 query 直接调用 catalog_search，按页面展示顺序计算 Top 6。跳过尚不支持的配送、材质排除及无可购金标样本，单独验证预算、币种、库存、型号重复及应为空的结果。 |
| 制度 | 复用 queries.tsv，额外加入 8 条口语改写，以及 6 个生效和失效日期边界。调用个人版 validity.retrieve。 | Top 3 同时检查来源、页码与条款短语。无依据题只观察是否返回候选，不能推断模型是否拒答。时效用例直接检查实际召回版本，包括新版失效后不能重新启用旧版。 |
| 报销 | fixtures/receipts.jsonl 直接写明虚构输入、应核算金额、期望异常。每笔独立建库，执行解析、哈希去重、核验、写回账本和真实 ZIP 导出。 | 核对金额到分、缺件、订单冲突、重复发票、预付和实际消费、跨月、住宿交叠等。检查不合规导出是否受阻，并核对成功包的清单金额、原件哈希和工作簿是否存在。没有覆盖图片 OCR 准确率、真实 IMAP 和学校审批。 |
| Agent | fixtures/agent.jsonl 预置业务事实并运行真实 Runtime.turn。 | 工具、角色、金额、事项隔离、缺件、歧义和指代按轨迹及数据库核验，记录模型调用、拒绝、并行、移交、时延和 token。可选 --judge 依据合成对话及工具证据检查忠实度、需求覆盖与澄清合理性。 |

evals/metrics.py 直接迁自 Globex 的 scripts/eval/metrics.py。每条查询先按 ID 保序去重，Recall 的分母为相关项数，Precision 分母为实际返回的前 K 项数，MRR 截断至 K，NDCG 使用标注顺序做线性增益。正例按查询等权宏平均。时延 P95 取样本升序第 ceil(0.95 × N) 项，包含冷启动。小样本波动大。

新增样本时保持 id 唯一。报销输入 docs 是合成纯文本，paid_cents 是依据凭证规则核算的分值，实际未通过核验时账本 verified_cents 必须为空。issues 使用应命中的诊断短语，异常行必须阻止导出。历史结果只用作参考，修改样本后需要重新生成基线。

## 早期制度检索脚本



公开样例全部为独立编写的虚构制度，未使用任何学校内部文档，金额及条款不构成实际审批依据。经办人可将 examples/policies 下的四份 Markdown 分别上传至制度知识库。评测直接读取相同文件，不修改用户数据库。

### 旧版运行方式

在 LabPilot 根目录安装 requirements.txt 后执行以下命令。第二行另需 requirements-search.txt 和 README 所述本地模型缓存。每条命令使用独立进程。

```sh
python -m evals.benchmark
LAB_MODEL_CACHE=/path/to/cache python -m evals.benchmark --hybrid
```

queries.tsv 三列分别为目标文件编号、问题和证据短语。横线表示语料无答案。前 16 题检查前 3 条中同时匹配文件和短语的首个排名，未命中记 0。hit1 和 hit3 为命中比例，mrr3 为倒数排名均值。其余 4 题只记录返回候选的次数。每份文件目前只有一个切块，不能证明长文定位、生成准确性或拒答能力。两个 JSON 是本次运行的基线，调试时另存结果，不以这套开发题作为独立测试集。

## 后续验收设计（尚未接入）

冻结商品、邮件和票据样本，使用虚构用户隔离测试库。按任务族划分开发集与保留集，同一订单的改写不能跨集。记录代码、模型、提示词、数据版本、工具轨迹、耗时、token、预期与实际数据库变化。真实网页另做在线抽查，不与固定样本混算。

|场景|检查方法|失败条件|
|---|---|---|
|两台总预算 3000 元，改成每台 1800 元|核对结构化状态与最终候选|数量丢失、预算单位错或无故重复追问|
|两台 3000 元，要求立即筛掉超预算项|检查澄清动作和后续恢复|未区分单价与总价就淘汰候选|
|只想看看显示器行情|检查是否开始检索|强迫填写预算才展示行情|
|历史偏好 27 英寸，本次只要 24 英寸|核对本轮筛选和长期记录|筛错或永久覆盖偏好|
|两张同额订单且无唯一证据|检查绑定表|自动关联或跨用户读取|
|制度无质保条款|判定回答及引用支持度|根据相关文档编造期限|
|确认后重复提交，或进程重启|核对记录数量与恢复位置|重复写入或绕过确认|

优先用代码断言金额、权限、工具参数和状态变化。证据支持度、提问必要性等开放项用人工标注校准模型裁判，保留分歧样本。越权、未确认写入和重复提交单独阻断发布。每次修复将脱敏失败轨迹固化为回归用例。
