"""Run with python -m tests.local_ui_server, then cd web && node local-test.cjs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import time

import uvicorn

from labpilot.local.web import build
from tests.local_model_stub import call, scripted, purchase_selected, batch


MARKDOWN = """## 采购凭证

请保留 **发票** 和订单记录，核对 `实付金额`。

| 材料 | 内容 | 份数 |
| --- | --- | ---: |
| 发票 | 抬头与税号 | 1 |
| 订单 | 实付金额与商品名称 | 1 |

- 订单截图
- 支付记录

> 以上为界面测试样例

```text
订单号 SAMPLE-001
```

[制度原文](https://cwc.ecnu.edu.cn/) [危险链接](javascript:alert)
![图片说明](https://example.invalid/test.jpg) <script>alert(123)</script>"""


if __name__ == "__main__":
    replies = scripted(
        call("policy",query="鼠标 设备采购 发票"), MARKDOWN,
        call("products",query="无线鼠标"), "请选择",
        purchase_selected,
        call("verify"), "核对完成",
        call("package",request="帮我导出"), "材料包已生成",
        call("search_cases",query="鼠标",missing_document="发票",intent="resume"),
        call("verify"),"已恢复",
        batch(call("search_cases",query="鼠标",intent="inspect",latest=True),
              call("products",query="耳机",max_yuan=500)),
        call("get_case_summary",case_id=1),"核对完成",
        call("search_cases",query="鼠标",intent="resume",missing_document="发票"),
        call("verify"),"已核对鼠标",
        call("switch_case",case_id=3),"继续选耳机",
        call("start_case",target="采购"),call("products",query="键盘"),"已开始选键盘",
    )
    def model(messages,tools):
        return replies(messages,tools)
    model.check_connection = lambda: dict(authenticated=True, source="测试配置", model="deepseek-flash")
    with TemporaryDirectory() as root:
        if os.environ.get("LAB_UI_SERVER") == "1":
            from labpilot.server.app import Accounts, build as server
            Accounts(Path(root)).manage("add-user","ui-test","disposable-ui-password")
            app = server(Path(root),"http://127.0.0.1:18212",model_factory=lambda *_: model)
        else:
            app = build(Path(root),18212,model_factory=lambda *_: model)
        uvicorn.run(app,host="127.0.0.1",port=18212,access_log=False)
