import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import tool

ROOT = Path(__file__).resolve().parent


def installation_id():
    path=os.path.normcase(str(Path(tool.SETTINGS_PATH).resolve()))
    return hashlib.sha256(path.encode("utf8")).hexdigest()


def workbench_url():
    settings=tool.load_settings()
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in range(17863,17880):
        origin=f"http://127.0.0.1:{port}"
        with socket.socket() as sock:
            sock.settimeout(.3)
            in_use=sock.connect_ex(("127.0.0.1",port))==0
        if in_use:
            try:
                with opener.open(origin+"/session",timeout=1) as response:
                    receipt=json.loads(response.read(65537))
                if receipt.get("installation")==installation_id():
                    return origin+"/transfer"
            except (ValueError,OSError): pass
            continue
        exe=Path(sys.executable)
        if exe.name.lower()=="pythonw.exe": exe=exe.with_name("python.exe")
        proc=subprocess.Popen([str(exe),"-B",str(ROOT/"web_transfer.py"),"--port",str(port),"--config",
                              tool.project_path(settings.get("config_path") or "config.yaml")],cwd=ROOT,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        for _ in range(30):
            if proc.poll() is not None: break
            try:
                with opener.open(origin+"/session",timeout=.3) as response:
                    if json.loads(response.read(65537)).get("installation")==installation_id():
                        return origin+"/transfer"
            except (ValueError,OSError): pass
            time.sleep(.1)
    raise RuntimeError("没有可用的本机迁移工作台端口。")
