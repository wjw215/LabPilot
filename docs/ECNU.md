# 华东师范大学公开资料

本地个人版使用 ./app.command 或 ./local.command 启动，默认检测 data/ecnu/policies。显式指定 --policies 可使用其他目录。请重启已经打开的后端以加载新代码。需要 requirements-search.txt 和 LAB_MODEL_CACHE（支持同级 globex/.cache/retrieval-models）。日常问答使用 BGE-small-zh-v1.5，模型权重未打包。正常对话仍需 DeepSeek。

data/ecnu/raw 存放原始 PDF、网页正文、公开链接及表格。data/ecnu/policies 是筛选后的索引来源，保留原页码。原文仅供个人核验，请勿连同业务材料发布到公开仓库。目录已由 .gitignore 忽略。历史版文档不进入日常检索。学校公开页仅供参考，未覆盖需要身份认证的校内栏目。

实验记录在 evals/runs/school，方法和限制见[校方资料评测](evaluation/LabPilot-ECNU-Eval.md)。原始查询及答案锚点为 evals/school/questions.tsv，历史对照为 archive.tsv。首次开发完成后，原 test 标记的问题已转为回归用途。

开发实验需要本地 BGE、bge-reranker-base 及额外的 MiniLM。MiniLM 使用 Xenova/paraphrase-multilingual-MiniLM-L12-v2 的版本 2c4055b12046f11709e9df2c122e59ffbdc2f900，将 tokenizer.json 和 onnx/model_quantized.onnx 放在 data/ecnu/minilm 根目录。运行 python -m evals.school.bench，随后按需执行 compare、paraphrase、extension 同名模块。请在实验副本操作，避免覆盖历史记录。python -m evals.school.answers --profile campus --name recheck 会用新目录调用真实模型并产生费用。archive.py 为一次性检查，已经保留锁和结果。
