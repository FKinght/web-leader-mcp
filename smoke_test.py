"""Local integration checks. Only the Python interpreter is used as a test CLI."""
import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def check(condition, label):
    if not condition:
        raise RuntimeError(label)


async def stdio(script, env, root, linked):
    params = StdioServerParameters(command=sys.executable, args=["-B", str(script)], env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, error=False, **args):
            result = await client.call_tool(name, args)
            check(result.isError == error, f"{name}: {result.content}")
            return result.content[0].text

        wd = str(root)
        listing = await call("list_dir", workdir=wd)
        check("example.txt" in listing, "missing file")
        await call("list_dir", True, workdir=str(root.parent))
        await call("read_file", True, workdir=wd, relative_path="../outside.txt")
        await call("write_file", True, workdir=wd, relative_path="example.txt", content="bad")
        task = dict(agent="probe", workdir=wd, mode="readonly", task="hello")
        for tool in ("dispatch_agent", "start_agent_task"):
            await call(tool, True, **task, out_file="example.txt")
        check((root / "example.txt").read_text() == "hello", "unexpected overwrite")
        team = json.loads(await call("list_team"))
        check(list(team["agents"]) == ["probe"] and team["agents"]["probe"]["available"]
              and "allowed_roots" not in team, "registry")
        print("PASS workspace boundaries, write guards, registry")
        if linked:
            matches = await call("search_text", workdir=wd, query="outside-marker")
            check("escape" not in listing and json.loads(matches)["count"] == 0, "link escape")
            print("PASS link filtering")
        sync = json.loads(await call("dispatch_agent", **task))
        check(sync["ok"] and sync["report"] == "isolated", "sync or child env")
        job = json.loads(await call("start_agent_task", **task))
        status = json.loads(await call("get_task_status", job_id=job["job_id"]))
        check(status["status"] == "completed" and status["report"] == "isolated", "async")
        await call("cancel_task", True, job_id=job["job_id"])
        print("PASS sync, async, child environment, stale cancellation")
        task["task"] = "sleep-probe"
        slow = json.loads(await call("start_agent_task", **task))
        await call("cancel_task", job_id=slow["job_id"])
        cancelled = json.loads(await call("get_task_status", job_id=slow["job_id"]))
        check(cancelled["status"] == "cancelled", "cancellation lost")
        expired = json.loads(await call("dispatch_agent", **task, timeout_sec=1))
        check(not expired["ok"] and "超时" in expired["error"], "timeout")
        print("PASS active cancellation and timeout")


def http(script, env, mode):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    secret = env["WLM_SECRET"]
    args = [sys.executable, "-B", str(script), "--transport", "http", "--port", str(port)]
    proc = subprocess.Popen(args, env={**env, "WLM_AUTH_MODE": mode},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            deadline = time.monotonic() + 15
            while True:
                try:
                    response = client.get("/healthz")
                    break
                except httpx.ConnectError:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("HTTP startup failed")
                    time.sleep(.1)
            check(response.status_code == 401, "private health")
            bearer = {"Authorization": "Bearer " + secret}
            check(client.get("/healthz", headers=bearer).json() == {"status": "ok"}, "health")
            check(client.get("/healthz", headers={"X-WLM-Token": secret}).status_code == 200, "X token")
            check(client.post("/mcp").status_code == 401, "anonymous MCP")
            check(client.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401,
                  "bad bearer")
            init = dict(jsonrpc="2.0", id=1, method="initialize",
                        params=dict(protocolVersion="2025-03-26", capabilities={},
                                    clientInfo=dict(name="probe", version="1")))
            for path, auth, allowed in [("/mcp", bearer, mode != "path"),
                                        ("/mcp/" + secret, {}, mode != "header")]:
                reply = client.post(path, json=init,
                                    headers={**auth, "Accept": "application/json, text/event-stream"})
                check(reply.status_code == (200 if allowed else 401), f"{mode} MCP {reply.status_code}")
            runtime = (script.parent / "runtime.json").read_text()
            check(secret not in runtime and set(json.loads(runtime)) ==
                  {"pid", "host", "port", "auth_mode", "started_at"}, "runtime metadata")
    finally:
        proc.terminate()
        logs = proc.communicate(timeout=10)[0]
        check(secret.encode() not in logs, "secret leaked in logs")
    print(f"PASS HTTP {mode}, health, runtime and logs")


async def main():
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        script = shutil.copyfile(Path(__file__).with_name("server.py"), base / "server.py")
        root = base / "workspace"
        root.mkdir()
        (root / "example.txt").write_text("hello")
        outside = base / "outside.txt"
        outside.write_text("outside-marker")
        linked = False
        try:
            (root / "escape.txt").symlink_to(outside)
            (root / "escape-dir").symlink_to(base, target_is_directory=True)
            linked = True
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 1314):
                raise
            print("SKIP Windows symlink permission")
            import _winapi

            external = base / "external"
            external.mkdir()
            (external / "marker.txt").write_text("outside-marker")
            try:
                _winapi.CreateJunction(str(external), str(root / "escape-junction"))
                linked = True
            except (AttributeError, OSError):
                print("SKIP Windows junction unavailable")
        config = base / "probe.json"
        probe = ["-c", (
            "import os, sys, time\n"
            "if sys.stdin.read().strip().endswith('sleep-probe'): time.sleep(10)\n"
            "print('leak' if any(k.startswith('WLM_') for k in os.environ) else 'isolated')"
        )]
        spec = dict(description="test", command="afl-test-python", fallback_paths=[sys.executable],
                    input_mode="stdin", output_mode="stdout", args_readonly=probe, args_write=probe)
        config.write_text(json.dumps({"probe": spec}), encoding="utf-8")
        env = {**os.environ, "WLM_ALLOWED_ROOTS": str(root), "WLM_ALLOW_WRITE": "0",
               "WLM_AGENTS_CONFIG": str(config), "WLM_TEAM_FILE": str(base / "team.md"),
               "WLM_PUBLIC_HEALTHZ": "0", "WLM_EXPOSE_LOCAL_PATHS": "0",
               "WLM_SECRET": secrets.token_urlsafe(24), "WLM_MAX_READ_BYTES": "2097152"}
        await stdio(script, env, root, linked)
        for mode in ("header", "path", "both"):
            http(script, env, mode)
        print("OK")


if __name__ == "__main__":
    asyncio.run(main())
