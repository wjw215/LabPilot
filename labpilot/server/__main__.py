"""Run with python -m labpilot.server --help."""
import argparse
import getpass
import os
from pathlib import Path

import uvicorn

from ..domain import ROOT
from ..local.web import default_catalog, DEMO, DIST, default_folder
from .accounts import Accounts
from .app import build
from .leases import Limits


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="LabPilot 实验室服务器")
    parser.add_argument("--root", type=Path, default=ROOT/"data"/"server")
    commands = parser.add_subparsers(dest="action", required=True)
    for operation in ("add-user", "reset-password", "disable", "enable"):
        commands.add_parser(operation).add_argument("name")
    serve = commands.add_parser("serve")
    serve.add_argument("--origin", required=True)
    serve.add_argument("--port", type=int, default=8213)
    serve.add_argument("--catalog", type=Path, default=default_catalog())
    serve.add_argument("--policies", type=Path, default=default_folder(DEMO))
    serve.add_argument("--total", type=int, default=8)
    serve.add_argument("--per-user", type=int, default=2)
    args = parser.parse_args()
    if args.action != "serve":
        password = None
        if args.action in ("add-user", "reset-password"):
            password = getpass.getpass("密码（至少12个字符）: ")
            if password != getpass.getpass("再次输入: "):
                parser.error("两次输入不一致")
        try:
            Accounts(args.root).manage(args.action, args.name, password)
        except ValueError as exc:
            parser.error(str(exc))
        print("账号已更新")
        return
    if not (DIST/"local.html").is_file():
        parser.error("请先执行 npm --prefix web run build")
    if not os.getenv("DEEPSEEK_API_KEY","").strip():
        parser.error("请由服务端环境设置 DEEPSEEK_API_KEY")
    client = None
    if "LAB_REDIS_URL" in os.environ:
        from redis import Redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry
        try:
            client = Redis.from_url(os.environ["LAB_REDIS_URL"], socket_timeout=2,
                                    socket_connect_timeout=2, retry=Retry(NoBackoff(), 0))
            client.ping()
        except Exception:
            parser.error("无法连接配置的 Redis，拒绝启动")
    else:
        print("未配置 LAB_REDIS_URL，使用单进程并发控制")
    try:
        limits = Limits(args.total, args.per_user, client)
        app = build(args.root, args.origin, limits=limits, catalog=args.catalog, policies=args.policies)
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
