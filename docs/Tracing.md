# 个人版追踪与回答评测

## 本地查看调用链

在项目目录启动网页或命令行时设置 `LAB_TRACE_DIR`，每条追踪保存为一个标准 OTLP JSON 文件。只查看本地追踪无需 Langfuse 账号。

```sh
LAB_TRACE_DIR="$PWD/data/traces" ./app.command
```

网页以聊天工作线程为根节点，命令行以一轮请求为根节点，评测以一条完整用例为根节点。响应的 trace_id 与文件名对应。追踪记录 Agent 节点、按需移交、上下文处理、模型调用及用量、并发读取、工具执行、附件解析、核验和状态保存。模型与裁判使用独立的 generation 节点。评分作为 eval.answer 的数字元数据，未写入 Langfuse 独立 Scores 表。商品双路并行时按父节点时长统计整体时间，不能将子节点耗时相加。

## 发送到 Langfuse

在启动进程前配置环境变量。默认关闭外发，不会读取其他项目的密钥。以下为 zsh 示例，密钥通过隐藏输入提供，在同一终端启动。使用项目实际的区域地址或本机回环地址，如 http://localhost:3000。配置了项目 ID 时采用 Bearer 与项目头，旧配置可改设 LANGFUSE_PUBLIC_KEY 并取消 LANGFUSE_PROJECT_ID，使用公私钥 Basic 认证。

```sh
read 'LANGFUSE_BASE_URL?Langfuse 服务根地址 '
read 'LANGFUSE_PROJECT_ID?项目 ID '
read -rs 'LANGFUSE_SECRET_KEY?Secret key '
echo
export LANGFUSE_BASE_URL LANGFUSE_PROJECT_ID LANGFUSE_SECRET_KEY LAB_OTLP=1
export LAB_TRACE_DIR="$PWD/data/traces"
./app.command
```

上报路径为 /api/public/otel/v1/traces，仅支持 HTTPS 或回环 HTTP，禁止跟随重定向。远端 HTTPS 上报遵循 HTTPS_PROXY 和 NO_PROXY，本机回环地址直接连接。每条追踪在根节点结束后上报，失败仅记录错误类型，不重做业务操作。在网页右上角点击当前助手名称，可从运行记录复制最近一次追踪 ID。在 Langfuse 项目中按 ID 查询以确认实际入库，仅显示 ID 不代表已成功上报。未设置 LAB_TRACE_DIR 时不写本地追踪文件。停止外发请取消 LAB_OTLP 并重启。

追踪不采集消息正文、工具参数或返回正文、文件名、票据、邮箱主题、密钥或异常文本。会话标识采用进程内随机密钥做 HMAC，重启后不再关联。追踪范围是 Agent 对话执行和评测，不覆盖独立的网页设置与手动管理操作。DeepSeek 正常处理请求所需的数据范围与追踪设置相互独立。

## 回答评测

```sh
./eval.command --suite agent --hybrid --judge --trace-dir "$PWD/data/eval-traces"
.venv/bin/python -m evals.judge_checks
```

第一条使用合成用例与临时数据库；省略 --hybrid 可只用 BM25。第二条单独运行四条固定裁判对照。两个命令均调用真实 DeepSeek 并计费。未传 --judge 时不发起裁判请求，正常用户对话不会自动送评。

规则检查工具、金额、角色、事项隔离、状态和证据。模型裁判另起一次同型号 DeepSeek 请求，不继承 Agent 的上下文、工具权限或规则分数。只给合成任务、答复及筛选后的卡片和事实。每项 0 至 2 分，检查事实忠实度、需求覆盖与澄清合理性；低于满分标记复核。裁判无权覆盖规则错误。非法输出最多再试一次，仍失败时阻断评测并保留规则结果。报告分别统计裁判和业务模型的用量。逐条证据、理由、分数与 trace_id 见 results.json；文件含合成对话正文，勿把私人材料加入测试集。

四条对照只检验预设条件，不能代表人工一致率。回答模型与裁判相同，可能存在共同偏差。人工复查应回看原请求、证据和回答，尤其注意模型是否误把参考报价作为实付，或把已登记理解为下单成功。
