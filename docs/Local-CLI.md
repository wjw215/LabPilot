# LabPilot Local · 终端版

在 Mac 项目目录运行。推荐 Python 3.11，依赖用 python3 -m pip install -r requirements.txt 安装。local.command 优先使用项目自己的 .venv，找不到时依次尝试上级 .venv、同级 globex 的 .venv 和系统 python3。它不启动旧 Web 服务。源码包不包含个人数据库或密钥。

## 上手

双击 local.command 使用 DeepSeek。优先读取环境变量 DEEPSEEK_API_KEY，其次读 ~/.zshrc 和 ~/.bashrc 的字面量赋值。按 HTTPS_PROXY、ALL_PROXY 顺序选择代理，并尊重 NO_PROXY。以下示例各行都是同一事项的输入，可以中途退出并再次启动。首次演示可统一加 --root /tmp/某个新目录 隔离模拟材料。默认接续编号最大的事项，更早的事项通过 /use 编号 打开。

~~~text
/new
帮我查一下学校鼠标报销规定
按这个规定找几款无线鼠标
第二款能报销吗
我买了第二款，帮我报销
/file examples/local/支付.txt
/file examples/local/发票.txt
/file examples/local/订单.txt
/export
~~~

示例制度和凭证为虚构数据。合成商品只展示在库的人民币规格，每个型号展示排序最靠前的合规规格及其参考价，开票能力未知。样本中的实付金额是 159 元，与参考价不同。示例仅演示凭证内部核对，不能证明商品归属或学校一定准予报销。

启动时优先使用已经安装的 [ShopSimulator 淘宝快照](ShopSimulator.md)，否则使用自带的合成商品库。要复现上述合成示例，可运行 `./local.command --catalog examples/catalog-v3.jsonl`。终端沿用当前工作区的通用采购经验，可在网页版提交或撤回对推荐的反馈。可用 --policies 指定本地 PDF、Markdown 或 TXT 制度目录。原始附件在登记前暂存于本地SQLite，登记后保存在用户目录，没有加密。仅添加明确指定的文件，不自动扫描目录。文本、PDF、PNG、JPEG 均限 8 MB，图片识别依赖本地 OCR。支持 CSV、XLSX 和 EML，见[使用指南](Local.md)。

建档、登记已购与到账需要核对确认单后输入 /confirm，也可输入 /cancel 取消。仅网页提供逐份授权外部视觉补识。

## DeepSeek 配置

~~~bash
./local.command --new --trace
~~~

默认读取 DEEPSEEK_API_KEY 环境变量或 ~/.zshrc、~/.bashrc 的字面量赋值。模型名可通过 LAB_LOCAL_MODEL 设置。默认 deepseek-flash。会向 DeepSeek 发送用户本轮文本、同事项近期云端对话、必要商品字段、制度原文片段及凭证类型、金额、核对结论。勿在对话里粘贴敏感信息。不会自动上传票据文件、原始 OCR 文本或邮箱授权码。请勿将未授权外发的制度用于对话。

新对话默认由采购助手接待，直接上传凭证时进入报销。后续沿用当前角色。DeepSeek 根据对话选择工具并按需移交。主循环最多六轮模型调用，摘要和附件归属判断可能额外调用模型，每轮最多五个工具，角色有独立工具白名单。同一用户输入最多发生一次角色切换。超时或中止可通过 /retry 重新执行待处理输入，可能产生新模型费用。暂不支持精确从上一个模型生成位置继续。

查询旧单时命令行会显示快照时间或提示重新核验。通过 /use 编号 进入原事项再补交材料。

## 常用操作

- /show 显示当前事项的商品和材料摘要。/list 查看所有事项，/new 新建，/use 1 切回第一项。
- /file 后接单个文件路径。也可从命令行重复传入 --file。内容相同的附件只保存一次，跨事项重复添加会阻止关联。
- /trace 查看本轮路由、工具耗时和模型返回的用量。--trace 每次都打印。轨迹不保存工具原文。/quit 退出。
- 明确说「帮我导出」或输入 /export 才会导出 ZIP，终端打印本地路径。材料包内含 Excel、清单和原件副本。相同内容重复导出会复用已校验的文件，原文件不会被覆盖。默认工作区 data/local，使用 --root 可指定其他位置。
- 用 /category API 服务、/category 云算力 或 /category 差旅 指定类别。错传材料时用 /show 查凭证 id，再用 /detach 编号 解除关联。原件和本地副本均保留。支持跨事项发票号码查重，未接入发票验真。
- /mail 邮箱地址 后按提示输入客户端授权码。输入「查邮箱」后用 /accept 1 2 选邮件，再用 /accept 1 选择附件。核对识别结果后用 /import 导入。/disconnect 断开。
- /remember 偏好内容 保存偏好，/forget 编号 删除偏好。

## 代码入口

- labpilot/local/orchestration.py 通过 LangChain 编排采购与报销 Agent。labpilot/local/runtime.py 管理权限、模型工具循环、角色移交和中断恢复。
- labpilot/local/store.py 保存版本化任务状态、商品展示快照、证据及执行记录。
- labpilot/local/tools.py 封装商品查询、制度检索和金额核对。
- labpilot/local/__main__.py 提供终端入口、本地附件授权和报销包导出。
- tests/test_local.py 使用临时 SQLite、合成材料和模拟模型进行回归。运行 python -m pytest tests/test_local.py -q。
