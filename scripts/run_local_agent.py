"""Start an isolated llama.cpp instance and the commerce Agent on loopback."""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "tmp" / "agent_runtime"
MODEL = RUNTIME / "qwen-local.gguf"
SERVER = RUNTIME / "bin" / "llama-server.exe"
ARCHIVE = RUNTIME / "llama.zip"
MODEL_HASH = "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"
SERVER_HASH = "8f3d4c007ce18d85ceb1258030510c4270a4a6d4cc6273a29ac348d4a580f9a9"
ZIP_HASH = "5d91f747a77f5418ba825ec7f6b7a51c31fdbada720a51ad6ba3c3982525fbef"


def verified(path, expected):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def fetch(url, path, sha256):
    if verified(path, sha256):
        return
    temp = path.with_suffix(path.suffix + ".partial")
    print(f"正在下载 {path.name}…", flush=True)
    with urlopen(url, timeout=120) as response, temp.open("wb") as stream:
        shutil.copyfileobj(response, stream)
    if not verified(temp, sha256):
        raise SystemExit(f"{temp} 未通过 SHA-256 校验")
    temp.replace(path)


def prepare():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    fetch("https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q8_0.gguf",
          MODEL, MODEL_HASH)
    if not verified(SERVER, SERVER_HASH):
        fetch("https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-win-cpu-x64.zip",
              ARCHIVE, ZIP_HASH)
        with ZipFile(ARCHIVE) as archive:
            archive.extractall(SERVER.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="下载并校验本机演示所需的 Windows x64 CPU 版本")
    parser.add_argument("--evaluate", action="store_true", help="依次运行两套真实模型评测后退出")
    parser.add_argument("--suite", choices=("business", "sql"), help="单独评测一个题组")
    parser.add_argument("--port", type=int, default=8787, help="演示网页端口")
    args = parser.parse_args()
    if args.prepare:
        prepare()
    if not verified(MODEL, MODEL_HASH) or not verified(SERVER, SERVER_HASH):
        parser.error("本地模型或 llama.cpp 缺失或校验失败。Windows x64 可添加 --prepare 重新准备。")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, AGENT_MODEL="Qwen3-0.6B", AGENT_API_KEY=token,
               AGENT_LLM_URL=base + "/v1/chat/completions", AGENT_HOST="127.0.0.1", AGENT_PORT=str(args.port))
    command = [str(SERVER), "-m", str(MODEL), "-a", env["AGENT_MODEL"], "-c", "8192", "-t", "6",
               "--host", "127.0.0.1", "--port", str(port), "--jinja", "--reasoning", "off",
               "--parallel", "1", "--no-ui", "--api-key", token]
    proc = subprocess.Popen(command, cwd=RUNTIME, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        opener = build_opener(ProxyHandler({}))
        req = Request(base + "/v1/models", headers={"Authorization": "Bearer " + token})
        for _ in range(120):
            if proc.poll() is not None:
                raise SystemExit(f"llama.cpp 启动失败，退出码 {proc.returncode}")
            try:
                with opener.open(req, timeout=1) as response:
                    if b"Qwen3-0.6B" in response.read():
                        break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            raise SystemExit("本机模型启动超时")
        if args.evaluate or args.suite:
            suites = [args.suite] if args.suite else ("business", "sql")
            codes = [subprocess.call([sys.executable, "scripts/evaluate_agent.py", "--mode", "llm",
                                      "--out-dir", "reports/evaluation/qwen3_06b", "--suite", suite],
                                     cwd=ROOT, env=env) for suite in suites]
            return int(any(codes))
        return subprocess.call([sys.executable, "-u", "-m", "agent.app"], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        return 130
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
