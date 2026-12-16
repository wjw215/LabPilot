# LabPilot 第二轮用例与评测

见[第二轮评测报告](../../docs/evaluation/LabPilot-Eval-v2.md)。datasets 中每行是一条 JSON 用例。id 定位结果，split 区分开发和测试，group 表示不可拆分的业务组或既有回归类别。旧题占用开发分区。新题已经完成一次测试，后续看过结果的迭代请把这些题作为回归。

## 只复算已保存的结果

逐题输出和生成过程仅保存在本地。仓库保留合成用例、冻结清单和汇总，直接克隆后可运行测试。复算历史报告需要本地已保存的逐题结果。在完整项目根目录、安装依赖的 Python 环境中执行。统计脚本读取本地记录和锁文件，不发起模型调用。测试模型权重无需随包分发。

```sh
python -m evals.round2.report
python -m pytest -q tests/test_round2.py
```

- results/summary.json 保存多模块汇总、每个套件的用量和重点复核 ID。tokens 各数组依次是请求数、输入、输出、命中缓存的输入。synthesis 为制作题库的一次性记录，复跑时可从用量中扣除。
- results/模块名/题号.json 保存逐项结果。policy 的 .rank.json 保存原配置前五段，.ablation.json 保存另外三路指标。只有测试题生成回答。负例没有召回率。product 仅保留 Globex 原有 83 条，results 为排序阶段结果，catalog_ui 是同一批题通过最终展示接口的独立结果。
- Agent 用例的 turns 是实际输入。uploads 的键从 0 开始，值为合成文本附件。checks 为每轮的预期金额和异常提示要点。结果中 trace_id 对应 traces 下的 OTLP 文件。没有要求读取个人邮箱或访问真实报销系统。
- receipt 的 paid_cents 为应核算金额，issues 为必须指出的异常子串。无异常时要校验实际导出的文件和金额。judge 的 expected 只用于评分后比对。dates 的 expected 为从零编号的有效版本、null 或 reject。
- synthesis 保存制度出题计划、可用结果及各次用量。首次部分格式错误仅留用量。生成器会拒绝覆盖题集。若要合成下一批数据，另建目录并先确定新事实和划分。

## 使用相同用例重新推理

完整项目使用 requirements.txt、requirements-search.txt 和 requirements-test.txt 对应环境。请指定本地 BGE 和交叉编码器缓存 LAB_MODEL_CACHE。分块对照另需 data/ecnu/minilm 目录内的 tokenizer.json 和 model_quantized.onnx。若同级有 globex/data/catalog-v3.jsonl，项目优先读取它，须与 examples/catalog-v3.jsonl 的 SHA-256 一致。

以下命令将新结果写到独立目录。policy、live 和 checks 会调用 DeepSeek 并产生费用，使用环境变量 DEEPSEEK_API_KEY 或已有 Shell 配置。业务代码、模型版本或运行时间变化均可能影响结果。请在本地运行，勿把密钥写入仓库。

```sh
export LP_RUN_DIR="$(mktemp -d)"
python -m evals.round2.products
python -m evals.round2.receipts
python -m evals.round2.policy
python -m evals.round2.live
python -m evals.round2.checks
python -m evals.round2.sensitivity
python -m evals.run --hybrid --suite product --out "$LP_RUN_DIR/catalog_ui"
python -m evals.round2.report
```

相同目录中已经写出的逐题结果不会被评分脚本覆盖。如需完整重跑，请另建运行目录。仅数据压缩包保留题集、冻结清单、出题证据、汇总和报告，不含完整项目环境，需使用完整包才能复算。
