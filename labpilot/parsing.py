"""Ephemeral cwd, restricted environment and bounded subprocess lifetime."""
import json
import os
import sys
from pathlib import Path
from subprocess import run, TimeoutExpired
from tempfile import TemporaryDirectory
from fastapi import HTTPException
from .domain import extract as parse, LIMIT, require


def extract(name,raw,*,policy=False):
    ext = Path(name).suffix.lower()
    if ext==".csv":
        require(0<len(raw)<=LIMIT,"文件为空或超过 8 MB")
        try:
            return [raw.decode("utf-8-sig")],"CSV"
        except UnicodeError:
            try:
                return [raw.decode("gb18030")],"CSV"
            except UnicodeError:
                raise HTTPException(422,"请将账单另存为 UTF-8 CSV")
    if ext not in (".xlsx",".pdf",".jpg",".jpeg",".png"):
        return parse(name,raw)
    require(0<len(raw)<=LIMIT,"文件为空或超过 8 MB")
    worker = Path(__file__).resolve().with_name("parser_worker.py")
    try:
        with TemporaryDirectory() as cwd:
            env = {"PATH":os.environ.get("PATH",os.defpath),"TMPDIR":cwd,"HOME":cwd}
            process = run([sys.executable,"-I","-X","utf8",str(worker),".policy" if policy and ext==".pdf" else ext],input=raw,
                          cwd=cwd,env=env,capture_output=True,timeout=45)
            require(process.returncode==0,"文件解析失败，请核对格式")
            output = json.loads(process.stdout)
            if "error" in output:
                raise HTTPException(422,output["error"])
            return output["pages"], output["method"]
    except (OSError,TimeoutExpired,ValueError,KeyError):
        raise HTTPException(422,"文件解析中断，请检查格式或改用文本")
