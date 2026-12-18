# LabPilot 实验室服务器

适用于一台实验室服务器、一个应用进程、多名同学使用浏览器登录。个人版 `app.command` 仍使用 `data/local`。请将反向代理指向新的服务端口8213，避免暴露未登录的个人版8212。

## 安装与建号

使用专用系统账号运行服务。以下命令都在项目根目录执行，数据默认写入 `data/server`。生产环境可把 `--root /var/lib/labpilot` 放在子命令之前，所有管理命令和服务必须使用同一个目录。目录仅授权服务账号访问，建议权限0700。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build

.venv/bin/python -m labpilot.server add-user alice
.venv/bin/python -m labpilot.server add-user bob
```

管理员通过终端交互输入至少12个字符的密码。无默认账号、公开注册或网页管理员入口。每个账号都可以使用采购和报销功能，Agent写入权限仍按角色限制。只有能访问服务端数据目录的运维人员才能管理账号。

```sh
.venv/bin/python -m labpilot.server reset-password alice
.venv/bin/python -m labpilot.server disable alice
.venv/bin/python -m labpilot.server enable alice
```

重置密码或变更启用状态会撤销已有登录。禁用保留该账号数据，重置密码不会自动启用账号。退出登录撤销当前Cookie并断开该账号的邮箱。已被受理的任务可能继续运行。不要把离组同学的账号改密码后交给新成员。

## 启动

通过服务管理器的私有环境文件注入 `DEEPSEEK_API_KEY`。全站共用该密钥，调用会产生费用。按需设置 `LAB_LOCAL_MODEL` 和 `LAB_REDIS_URL`，不要把密钥或Redis密码写进仓库、网页或命令行参数。

仅在服务器本机试用时，可以执行以下命令并打开 http://127.0.0.1:8213/ 。

```sh
.venv/bin/python -m labpilot.server serve --origin http://127.0.0.1:8213
```

提供给同学使用时，设置实际的外部HTTPS源地址，包括非默认端口，不包含路径。应用只监听本机回环地址。选择独立域名，避免与其他应用共用源。

```sh
.venv/bin/python -m labpilot.server serve --origin https://pilot.lab.example.edu --port 8213 --total 8 --per-user 2
```

在已有TLS证书的Nginx站点中加入以下配置。建议限制访问到校园网或VPN。保持原始Host、Origin和Cookie，关闭响应缓冲以便流式输出，禁止把项目目录映射为静态目录。

```nginx
location / {
    client_max_body_size 42m;
    proxy_pass http://127.0.0.1:8213;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_buffering off;
    proxy_read_timeout 180s;
}
```

首次登录可分别用两个浏览器配置文件验证。给Alice添加偏好、上传一份示例凭证，切换到Bob确认他的工作区为空。两人都可能有1号事项，编号只在个人库中有效。

## 身份与数据边界

- Globex校验签名身份和资源归属。这里由账号密码换取有效期12小时的随机会话，数据库只存会话令牌的摘要。密码使用独立随机盐和scrypt。每个账号5分钟内最多连续尝试5次，成功后清零。登录计算最多并发2次。
- HTTPS模式使用Secure、HttpOnly、SameSite=Strict的Cookie。页面请求携带与本次登录绑定的校验值，旧标签页不能用另一账号的Cookie继续修改数据。账号管理库为 `accounts.sqlite3`。
- 服务端根据登录查询得到随机用户ID，为每个人打开独立的 `users/<uid>/local.sqlite3`。Case、会话、凭证引用、偏好和业务追踪在该库，原件登记后存入对应用户目录的 files/。导出包保存在同一用户目录下。个人版旧数据不自动迁移。数据库级隔离由分库实现，服务器运维人员仍可读取磁盘上的明文文件。
- 每次登录独立持有邮箱授权和一次性预览票据。退出时清理，重启后需重新连接。多进程时需要同一登录的请求落在同一进程。服务器没有本机目录授权入口。邮箱授权码仅在进程内保存，30分钟后断开。商品库和制度库共用，只放允许全员访问的内容。用 `--catalog` 和 `--policies` 选择资料，部署前核对示例与正式制度。向量检索配置见[单机指南](Local.md)。
- 原始附件默认在服务器解析。可选的外部视觉补识会发送用户逐份勾选的未脱敏票面，配置见[单机指南](Local.md)。对话、偏好、必要的业务摘要和核对结果可能发往DeepSeek。Linux图片识别可安装Tesseract及简体中文和英文语言包，纯扫描PDF建议先做OCR。启用追踪后还应限制追踪目录和Langfuse访问权限。
- 给服务器磁盘及备份设置访问限制和加密。建议停服后整体备份数据目录，包含账号库、所有用户库、WAL及导出材料。不要单独复制运行中的SQLite主文件。

密码与浏览器会话配置可对照OWASP的[密码存储指南](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)和[会话管理指南](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)。

## 并发和故障处理

默认在单进程内分配名额。设置 `LAB_REDIS_URL=redis://127.0.0.1:6379/0` 后使用Redis，在受信网络中为该部署准备独立的Redis实例或逻辑库，限制访问并避免淘汰租约键。应用需有执行Lua和读写租约键的权限。配置了Redis但无法连接时拒绝启动。

| 场景 | 行为 |
| --- | --- |
| 两名同学同时处理各自的1号事项 | 使用不同用户ID和不同数据库，可同时运行 |
| 同一用户多个窗口写同一事项 | 对话与事项互斥，冲突返回409。切换事项时保留原锁并申请目标锁，写入时再校验事项版本和会话焦点 |
| 用户正在处理采购，另开报销任务 | 独立对话各占一个名额。默认每人2个、全站8个，连接检测也占名额。手动编辑只占事项锁 |
| 超过上限 | 新请求返回429。没有排队或自动重试 |
| Redis暂时不可用 | 新任务拒绝执行并返回503。流式请求开始后通过错误事件告知。已有任务在续租或写入检查失败时停止推进 |
| 服务中断 | Redis租约到期释放。重新登录后可手动继续已保存的待处理请求 |

Redis模式用带随机持有者标识的 `SET NX PX` 申请名额和事项锁，默认30秒过期，每10秒通过Lua校验归属并续租。保存Agent检查点时再次核验，释放只删除本任务持有的键。SQLite照常使用写事务和版本检查。Redis只协调并发，不存储对话和票据。

这里限制的是同时运行的任务数，未限制每分钟模型调用量或总费用。当前仅支持单机单进程部署。停止按钮、邮箱连接和后台执行仍由进程内存维护，没有引入Redis Streams、跨进程接管或自动重放。

## 验证

```sh
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q tests/test_server.py tests/test_server_leases.py
LAB_TEST_REDIS_BIN="$(command -v redis-server)" .venv/bin/python -m pytest -q tests/test_server_leases.py
```

默认使用支持Lua的模拟Redis。提供Redis二进制路径后，测试启动独立临时进程，仅使用Unix套接字。前端联调可在两个终端分别运行 `LAB_UI_SERVER=1 .venv/bin/python -m tests.local_ui_server` 和 `LAB_UI_SERVER=1 npm --prefix web test`。测试用户和脚本模型仅在临时工作区使用。


### 通用采购经验

部署前按 [ShopSimulator 指南](ShopSimulator.md) 建立 SKU 索引。嵌入式 Qdrant 对目录加独占锁，同一索引建议仅由一个服务进程打开。多进程竞争时未拿到索引的进程降级为关键词检索，具体状态见检索诊断。

同一服务根目录下的账号共用 `experience.sqlite3` 和 `experience.qdrant`。共享内容包括随机事件标识、版本、处理状态、经审核的通用采购经验和向量。请将经验库和向量目录一同纳入备份与访问控制。个人偏好、对话、推荐列表、对应的投票状态仍留在账号目录。用户可在原列表撤回自己的反馈。旧版类目投票不会转入共享库。
