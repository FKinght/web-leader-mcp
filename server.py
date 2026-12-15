r"""web-leader-mcp v2: Local Multi-Agent & Workspace MCP Server (Windows / Python).

Set WLM_ALLOWED_ROOTS before starting. See README.md.
"""

from __future__ import annotations

import argparse
import atexit
import hmac
import re
import signal
import fnmatch
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "jobs"
SECRET_FILE = BASE_DIR / "secret.txt"
RUNTIME_FILE = BASE_DIR / "runtime.json"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "dist",
    "build",
}

BLOCKED_SYSTEM_PREFIXES = [
    Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(),
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")).resolve(),
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")).resolve(),
]

if os.name != "nt":
    BLOCKED_SYSTEM_PREFIXES = [Path(p).resolve() for p in ("/etc", "/usr", "/bin", "/sbin", "/root")]

ModeType = Literal["readonly", "write"]
ANTI_NESTING_HEADER = os.getenv(
    "WLM_ANTI_NESTING_HEADER", "请独立完成任务，禁止调用其他 Agent 或团队调度工具。"
)


def _expose() -> bool:
    return os.getenv("WLM_EXPOSE_LOCAL_PATHS") == "1"


def _read(path: Path) -> str:
    limit = int(os.getenv("WLM_MAX_READ_BYTES", "2097152"))
    if not path.is_file():
        raise FileNotFoundError("不是普通文件或不存在")
    if path.stat().st_size > limit:
        raise ValueError("文件超过 WLM_MAX_READ_BYTES")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("文件超过 WLM_MAX_READ_BYTES")
    return data.decode("utf-8", errors="replace")


def _registry() -> dict[str, dict[str, Any]]:
    override = os.getenv("WLM_AGENTS_CONFIG")
    paths = [Path(override).expanduser()] if override else [
        BASE_DIR / "agents.json", BASE_DIR / "agents.example.json"
    ]
    for path in paths:
        if not path.exists() and not override:
            continue
        agents = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(agents, dict):
            raise ValueError("Agent registry must be a JSON object")
        for name, spec in agents.items():
            if not re.fullmatch("[a-z0-9-]{1,64}", name) or not isinstance(spec, dict):
                raise ValueError("Invalid agent definition")
            if (not isinstance(spec.get("description"), str)
                    or spec.get("input_mode") not in ("stdin", "task_file_prompt", "prompt_arg")
                    or spec.get("output_mode") not in ("stdout", "file_arg")):
                raise ValueError(f"Invalid agent modes or description: {name}")
            for key in ("command", "windows_command"):
                cmd = spec.get(key, spec.get("command"))
                if not isinstance(cmd, str) or not re.fullmatch(r"[\w.+-]+", cmd):
                    raise ValueError(f"Invalid {key}: {name}")
            for key in ("fallback_paths", "args_readonly", "args_write"):
                values = spec.get(key, [] if key == "fallback_paths" else None)
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    raise ValueError(f"Invalid {key}: {name}")
        return agents
    return {"codex": dict(description="Codex CLI", command="codex", windows_command="codex.cmd",
                          input_mode="stdin", output_mode="file_arg",
                          args_readonly=["exec", "-s", "read-only", "-o", "{out_file}", "-"],
                          args_write=["exec", "-s", "workspace-write", "-o", "{out_file}", "-"])}


AGENTS = _registry()


mcp = FastMCP("web-leader-mcp", stateless_http=True)

_JOBS_LOCK = threading.RLock()
_ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _get_or_create_secret() -> str:
    if "WLM_SECRET" in os.environ:
        return os.environ["WLM_SECRET"]
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").rstrip("\r\n")
    token = secrets.token_urlsafe(32)
    with os.fdopen(os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(token + "\n")
    return token


def _allowed_roots() -> list[Path]:
    raw = os.environ.get("WLM_ALLOWED_ROOTS", "").strip()
    if not raw:
        return []
    roots: list[Path] = []
    for item in raw.split(os.pathsep):
        item = item.strip()
        if item:
            roots.append(Path(item).expanduser().resolve())
    return roots


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_workdir(workdir: str) -> Path:
    path = Path(workdir).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise ValueError("工作目录不存在")
    for blocked in BLOCKED_SYSTEM_PREFIXES:
        if _is_relative_to(path, blocked):
            raise ValueError("拒绝访问系统目录")
    allowed = _allowed_roots()
    if not allowed or not any(_is_relative_to(path, r) for r in allowed):
        detail = str(allowed) if _expose() else ""
        raise ValueError("目录不在白名单内 " + detail)
    return path


def _linked(p: Path) -> bool:
    return (p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            or (os.name == "nt" and p.exists() and bool(p.lstat().st_file_attributes & 0x400)))


def _inside(root: Path, p: Path) -> bool:
    try:
        resolved = p.resolve()
        return (not _linked(p) and resolved.is_relative_to(root)
                and not any(resolved.is_relative_to(b) for b in BLOCKED_SYSTEM_PREFIXES))
    except (OSError, RuntimeError, ValueError):
        return False


def _safe_join(root: Path, relative_path: str | Path) -> Path:
    rel = Path(relative_path)
    if rel.anchor or ".." in rel.parts or (os.name == "nt" and ":" in str(rel)):
        raise ValueError("路径越界")
    p = root
    for part in rel.parts:
        p /= part
        if not _inside(root, p):
            raise ValueError("路径越界或包含链接")
    return p


def _expand(value: str) -> str:
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
        default = str(Path.home()) if key in ("HOME", "USERPROFILE") else ""
        value = value.replace("${" + key + "}", os.getenv(key, default))
    return value


def _resolve_cmd(spec: dict) -> str | None:
    if os.name == "nt" and spec.get("windows_command"):
        found = shutil.which(spec["windows_command"])
        if found:
            return found
    found = shutil.which(spec["command"])
    if found:
        return found
    for value in spec.get("fallback_paths", []):
        p = Path(_expand(value)).expanduser()
        if p.is_absolute() and p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("WLM_")}


def _run_git(workdir: Path, args: list[str]) -> str:
    git_exe = shutil.which("git")
    if not git_exe:
        return "(未检测到 git)"
    try:
        return _git_output(workdir, git_exe, args)
    except (OSError, subprocess.TimeoutExpired):
        return "(git 执行失败或超时)"


def _git_output(workdir: Path, git_exe: str, args: list[str]) -> str:
    proc = subprocess.run(
        timeout=10,
        env=dict(_child_env(), GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"),
        args=[git_exe, *args],
        cwd=str(workdir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        return f"(非 git 仓库或执行失败: {proc.stderr.strip()})"
    return proc.stdout.strip()


def _kill_pid_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"), "/PID", str(pid), "/T", "/F"],
            timeout=5, env=_child_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


def _job_path(job_id: str) -> Path:
    safe_id = "".join(ch for ch in job_id if ch.isalnum() or ch in ("-", "_"))
    if not safe_id or safe_id != job_id:
        raise ValueError(f"非法 job_id: {job_id}")
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    return JOBS_DIR / f"{safe_id}.json"


def _save_job(job_id: str, data: dict[str, Any]) -> None:
    path = _job_path(job_id)
    tmp = path.with_suffix(".tmp")
    with _JOBS_LOCK:
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
            newline="\n",
        )
        tmp.replace(path)


def _load_job(job_id: str) -> dict[str, Any]:
    path = _job_path(job_id)
    if not path.exists():
        raise FileNotFoundError(f"找不到任务记录: {job_id}")
    with _JOBS_LOCK:
        if _linked(path) or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("无效或过大的任务记录")
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))


def _prepare_agent_run(
    agent: str,
    mode: ModeType,
    task: str,
    workdir: str,
    out_file: str,
) -> dict[str, Any]:
    root = _resolve_workdir(workdir)
    if out_file and (mode != "write" or os.getenv("WLM_ALLOW_WRITE") != "1"):
        raise ValueError("当前模式禁止指定 out_file")
    if mode == "write" and os.getenv("WLM_ALLOW_WRITE") != "1":
        raise PermissionError("Set WLM_ALLOW_WRITE=1 to enable write mode")
    if mode not in ("readonly", "write") or agent not in AGENTS:
        raise ValueError("未知 Agent 或模式")
    if out_file and (mode != "write" or not re.fullmatch(r"[A-Za-z0-9_./\\-]+", out_file)
                     or ".." in out_file or out_file.endswith(("/", "\\", "."))
                     or any(p.endswith(".") or Path(p).is_reserved() for p in Path(out_file).parts)):
        raise ValueError("禁止自定义输出或输出路径不安全")
    job_id = f"{agent}-{secrets.token_hex(6)}"
    task_rel = Path(f".tmp/tasks/task-{job_id}.md")
    out_rel = Path(out_file or f".tmp/out-{job_id}.md")
    task_abs = _safe_join(root, task_rel)
    out_abs = _safe_join(root, out_rel)
    if out_abs.exists() and (not out_abs.is_file() or out_abs.stat().st_nlink != 1):
        raise ValueError("输出必须是普通文件")
    spec = AGENTS[agent]
    exe = _resolve_cmd(spec)
    if not exe:
        raise FileNotFoundError("找不到命令 " + spec["command"])
    guarded = (ANTI_NESTING_HEADER + "\n\n" if ANTI_NESTING_HEADER else "") + task.strip() + "\n"
    prompt = guarded
    if spec["input_mode"] == "task_file_prompt":
        prompt = f"请读取并执行 {task_rel.as_posix()} 中的任务并输出最终报告。"
    fields = dict(task_file=task_rel.as_posix(), out_file=out_rel.as_posix(), prompt=prompt)
    cmd = [exe] + [re.sub(r"\{(prompt|task_file|out_file)\}", lambda m: fields[m[1]], _expand(a))
                   for a in spec["args_" + mode]]
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        if any(re.search(r'[&|<>^%!"()\r\n]', a) for a in cmd):
            raise ValueError("批处理参数不安全，请使用 stdin 或 task_file_prompt")
    task_abs.parent.mkdir(parents=True, exist_ok=True)
    with task_abs.open("x", encoding="utf-8", newline="\n") as f:
        f.write(guarded)
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    if not out_file:
        out_abs.touch(exist_ok=False)
    return dict(job_id=job_id, root=root, task_rel=task_rel, out_rel=out_rel, out_abs=out_abs,
                cmd=cmd, stdin_text=guarded if spec["input_mode"] == "stdin" else None,
                env=dict(_child_env(), PYTHONIOENCODING="utf-8"), git_before=_status(root))


def _status(root: Path) -> str:
    return _run_git(root, ["status", "--short", "--", ".", ":(exclude).tmp/out-*.md",
                           ":(exclude).tmp/tasks/task-*.md"])


def _finalize_result(agent, mode, root, out_abs, git_before, returncode, stdout_text, stderr_text):
    out_abs = _safe_join(root, out_abs.relative_to(root))
    if AGENTS[agent]["output_mode"] == "stdout":
        if out_abs.exists() and (not out_abs.is_file() or out_abs.stat().st_nlink != 1):
            raise ValueError("输出文件类型异常")
        out_abs.write_text(stdout_text.strip(), encoding="utf-8", newline="\n")
    report = _read(out_abs).strip() if out_abs.exists() else ""
    git_after = _status(root)

    warnings: list[str] = []
    ok = returncode == 0
    if not ok:
        warnings.append(f"进程退出码非 0: {returncode}")
    if not report or report.lower() == "no output produced":
        ok = False
        warnings.append("输出文件为空或返回 no output produced，请检查权限、工作区路径或额度。")
    if mode == "readonly" and git_after != git_before:
        warnings.append("警告: 只读模式下 git status 发生变化，疑似越界修改文件，请立即核查并撤回！")

    return {
        "ok": ok,
        "exit_code": returncode,
        "warnings": warnings,
        "git_status_before": git_before,
        "git_status_after": git_after,
        "stderr_tail": (stderr_text or "")[-1500:],
        "report": report,
    }


def _spawn(prep):
    proc = subprocess.Popen(
        prep["cmd"],
        cwd=str(prep["root"]),
        stdin=subprocess.PIPE if prep["stdin_text"] is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        env=prep["env"],
        start_new_session=os.name != "nt",
        creationflags=CREATE_NO_WINDOW,
    )

    _ACTIVE_PROCS[prep["job_id"]] = proc
    return proc


def _stop(proc):
    try:
        if os.name != "nt" or proc.poll() is None:
            _kill_pid_tree(proc.pid)
        proc.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass


@atexit.register
def _cleanup():
    with _JOBS_LOCK:
        for proc in _ACTIVE_PROCS.values():
            _stop(proc)


def _collect(proc, prep, agent, mode, timeout_sec):
    try:
        stdout, stderr = proc.communicate(input=prep["stdin_text"], timeout=timeout_sec)
        return _finalize_result(agent, mode, prep["root"], prep["out_abs"], prep["git_before"],
                                proc.returncode, stdout or "", stderr or "")
    except BaseException:
        _stop(proc)
        raise


def _run_job_thread(job_id, proc, prep, agent, mode, timeout_sec):
    try:
        try:
            result = _collect(proc, prep, agent, mode, timeout_sec)
            result["report_total_chars"] = len(result.pop("report"))
            result["status"] = "completed" if result["ok"] else "failed"
        except subprocess.TimeoutExpired:
            result = dict(status="timeout", ok=False, error=f"执行超时 ({timeout_sec}s)")
        except Exception as exc:
            result = dict(status="failed", ok=False, error=type(exc).__name__)
        with _JOBS_LOCK:
            data = _load_job(job_id)
            if data["status"] == "running":
                data.update(result, finished_at=_now_iso())
                _save_job(job_id, data)
    finally:
        with _JOBS_LOCK:
            _ACTIVE_PROCS.pop(job_id, None)


@mcp.tool()
def list_team() -> str:
    """列出配置的 Agent、输入输出模式、CLI 可用性和团队说明。"""
    team = Path(os.getenv("WLM_TEAM_FILE", "~/.agents/team.md")).expanduser()
    agents = {}
    for name, spec in AGENTS.items():
        exe = _resolve_cmd(spec)
        agents[name] = dict(description=spec["description"], input_mode=spec["input_mode"],
                            output_mode=spec["output_mode"], available=bool(exe),
                            command=(exe if _expose() else Path(exe).name) if exe else spec["command"])
    data = dict(server="web-leader-mcp", agents=agents, team_md=_read(team) if team.exists() else "")
    if _expose():
        data.update(team_file=str(team), allowed_roots=list(map(str, _allowed_roots())))
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def start_agent_task(
    agent: str,
    mode: ModeType,
    task: str,
    workdir: str,
    out_file: str = "",
    timeout_sec: int = 900,
) -> str:
    """【网页端首选】异步派活给指定子 Agent，立即返回 job_id，避免 HTTP 超时。

    提交后请调用 get_task_status(job_id) 轮询结果。
    """
    if not 1 <= timeout_sec <= 3600:
        raise ValueError("timeout_sec must be 1..3600")
    prep = _prepare_agent_run(agent, mode, task, workdir, out_file)
    job_id = prep["job_id"]
    with _JOBS_LOCK:
        proc = _spawn(prep)
        try:
            job_data: dict[str, Any] = {
                "job_id": job_id,
                "status": "running",
                "ok": None,
                "agent": agent,
                "mode": mode,
                "pid": proc.pid,
                "workdir": str(prep["root"]),
                "task_file": prep["task_rel"].as_posix(),
                "out_file": prep["out_rel"].as_posix(),
                "out_abs": str(prep["out_abs"]),
                "timeout_sec": timeout_sec,
                "started_at": _now_iso(),
                "finished_at": None,
                "git_status_before": prep["git_before"],
                "git_status_after": None,
                "warnings": [],
            }
            _save_job(job_id, job_data)


            worker = threading.Thread(
                target=_run_job_thread,
                args=(job_id, proc, prep, agent, mode, timeout_sec),
                daemon=True,
            )
            worker.start()
        except BaseException:
            _stop(proc)
            _ACTIVE_PROCS.pop(job_id, None)
            raise

    return json.dumps(
        {
            "job_id": job_id,
            "status": "running",
            "agent": agent,
            "mode": mode,
            "pid": proc.pid,
            "task_file": prep["task_rel"].as_posix(),
            "out_file": prep["out_rel"].as_posix(),
            "hint": "任务已在后台启动，请调用 get_task_status(job_id, wait_sec=15) 获取进度与报告。",
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def get_task_status(
    job_id: str,
    wait_sec: int = 15,
    max_report_chars: int = 12000,
) -> str:
    """查询异步任务状态；可选短等待(0~25秒)减少轮询次数，完成后返回报告内容。"""
    wait_sec = max(0, min(wait_sec, 25))
    deadline = time.monotonic() + wait_sec

    if not 0 <= max_report_chars <= 200000:
        raise ValueError("max_report_chars must be 0..200000")
    while True:
        with _JOBS_LOCK:
            data = _load_job(job_id)
            if data["status"] != "running":
                break
            if job_id not in _ACTIVE_PROCS:
                data.update(status="interrupted", ok=False, error="后台进程已丢失")
                _save_job(job_id, data)
                break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    result = dict(data)
    if not _expose():
        result.pop("workdir", None)
    out_abs_str = result.pop("out_abs", "")
    if result.get("status") in ("completed", "failed") and out_abs_str:
        out_path = _safe_join(_resolve_workdir(data["workdir"]), data["out_file"])
        if out_path.exists():
            full_report = _read(out_path).strip()
            result["report_total_chars"] = len(full_report)
            if len(full_report) > max_report_chars:
                result["report"] = full_report[:max_report_chars]
                result["report_truncated"] = True
                result["hint"] = (
                    f"报告已截断为前 {max_report_chars} 字符，完整内容请调用 "
                    f"read_file(workdir, '{result['out_file']}') 分段读取。"
                )
            else:
                result["report"] = full_report
                result["report_truncated"] = False

    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def list_tasks(limit: int = 10) -> str:
    """列出最近派发的异步任务及当前状态。"""
    limit = max(1, min(limit, 50))
    if not JOBS_DIR.exists():
        return json.dumps({"tasks": []}, ensure_ascii=False, indent=2)
    files = sorted(JOBS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    items: list[dict[str, Any]] = []
    for p in files[:limit]:
        try:
            d = _load_job(p.stem)
            items.append(
                {
                    "job_id": d.get("job_id"),
                    "status": d.get("status"),
                    "agent": d.get("agent"),
                    "mode": d.get("mode"),
                    "workdir": d.get("workdir") if _expose() else None,
                    "out_file": d.get("out_file"),
                    "started_at": d.get("started_at"),
                    "finished_at": d.get("finished_at"),
                }
            )
        except Exception:
            continue
    return json.dumps({"tasks": items}, ensure_ascii=False, indent=2)


@mcp.tool()
def cancel_task(job_id: str) -> str:
    """强制终止一个仍在运行的异步子 Agent 任务。"""
    with _JOBS_LOCK:
        data = _load_job(job_id)
        proc = _ACTIVE_PROCS.get(job_id)
        if data["status"] != "running" or proc is None or proc.poll() is not None:
            raise ValueError("任务未在当前服务中运行")
        _stop(proc)
        if proc.poll() is None:
            raise RuntimeError("无法终止任务")
        data.update(status="cancelled", ok=False, finished_at=_now_iso())
        _save_job(job_id, data)
        return json.dumps(dict(job_id=job_id, status="cancelled", pid=proc.pid))


@mcp.tool()
def dispatch_agent(
    agent: str,
    mode: ModeType,
    task: str,
    workdir: str,
    out_file: str = "",
    timeout_sec: int = 900,
) -> str:
    """同步派活（仅建议本地 stdio 或 30 秒内短任务使用；网页端长任务请改用 start_agent_task）。"""
    if not 1 <= timeout_sec <= 3600:
        raise ValueError("timeout_sec must be 1..3600")
    prep = _prepare_agent_run(agent, mode, task, workdir, out_file)
    with _JOBS_LOCK:
        proc = _spawn(prep)
    try:
        result = _collect(proc, prep, agent, mode, timeout_sec)
    except subprocess.TimeoutExpired:
        result = dict(ok=False, error=f"执行超时 ({timeout_sec}s)")
    finally:
        with _JOBS_LOCK:
            _ACTIVE_PROCS.pop(prep["job_id"], None)
    return json.dumps(dict(agent=agent, mode=mode, task_file=prep["task_rel"].as_posix(),
                           out_file=prep["out_rel"].as_posix(), **result), ensure_ascii=False)


# ===================== 2. 工作区读写与检索工具 =====================


@mcp.tool()
def list_dir(
    workdir: str,
    relative_path: str = ".",
    max_depth: int = 2,
    max_entries: int = 200,
) -> str:
    """浏览工作区目录结构（自动忽略 .git / node_modules / .venv）。"""
    root = _resolve_workdir(workdir)
    start_dir = _safe_join(root, relative_path)
    if not start_dir.exists() or not start_dir.is_dir():
        raise ValueError("目录不存在")

    max_depth = max(1, min(max_depth, 5))
    max_entries = max(10, min(max_entries, 500))
    entries: list[dict[str, Any]] = []
    truncated = False

    def _walk(current: Path, depth: int) -> None:
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            children = sorted(
                (p for p in current.iterdir() if _inside(root, p)), key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except OSError:
            return
        for child in children:
            if child.name in IGNORED_DIRS:
                continue
            if len(entries) >= max_entries:
                truncated = True
                return
            rel = child.relative_to(root).as_posix()
            if child.is_dir():
                entries.append({"type": "dir", "path": rel + "/"})
                _walk(child, depth + 1)
            else:
                try:
                    st = child.stat()
                    entries.append(
                        {
                            "type": "file",
                            "path": rel,
                            "size_bytes": st.st_size,
                            "modified": datetime.fromtimestamp(st.st_mtime).strftime(
                                "%Y-%m-%d %H:%M"
                            ),
                        }
                    )
                except OSError:
                    continue

    _walk(start_dir, 1)
    return json.dumps(
        {
            "workdir": str(root) if _expose() else ".",
            "base": start_dir.relative_to(root).as_posix() or ".",
            "count": len(entries),
            "truncated": truncated,
            "entries": entries,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def read_file(
    workdir: str,
    relative_path: str,
    start_line: int = 1,
    max_lines: int = 300,
) -> str:
    """分页读取工作区内的 Markdown / 文本 / 代码文件 (UTF-8)。"""
    root = _resolve_workdir(workdir)
    target = _safe_join(root, relative_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError("文件不存在")

    start_line = max(1, start_line)
    max_lines = max(1, min(max_lines, 1000))
    lines = _read(target).splitlines()
    total = len(lines)
    slice_lines = lines[start_line - 1 : start_line - 1 + max_lines]
    end_line = start_line - 1 + len(slice_lines)

    return json.dumps(
        {
            "path": target.relative_to(root).as_posix(),
            "total_lines": total,
            "start_line": start_line,
            "end_line": end_line,
            "has_more": end_line < total,
            "content": "\n".join(slice_lines),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def write_file(
    workdir: str,
    relative_path: str,
    content: str,
    mode: Literal["overwrite", "append"] = "overwrite",
) -> str:
    """在工作区内写入或追加 Markdown / 文本文件 (UTF-8 无 BOM)，自动建父目录。"""
    if os.getenv("WLM_ALLOW_WRITE") != "1":
        raise PermissionError("File writes disabled")
    root = _resolve_workdir(workdir)
    target = _safe_join(root, relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    if mode not in ("append", "overwrite"):
        raise ValueError("Invalid write mode")
    with target.open("a" if mode == "append" else "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return json.dumps(
        {
            "ok": True,
            "path": target.relative_to(root).as_posix(),
            "mode": mode,
            "bytes": len(content.encode("utf-8")),
            "lines": len(content.splitlines()),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def search_text(
    workdir: str,
    query: str,
    relative_path: str = ".",
    glob: str = "*",
    max_matches: int = 50,
) -> str:
    """在工作区内按关键词不区分大小写检索文本（适合搜选题库、笔记和草稿）。"""
    root = _resolve_workdir(workdir)
    start_dir = _safe_join(root, relative_path)
    if not start_dir.exists():
        raise ValueError("路径不存在")

    needle = query.lower()
    max_matches = max(1, min(max_matches, 200))
    matches: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(start_dir):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and _inside(root, Path(dirpath) / d)]
        for fname in filenames:
            if not fnmatch.fnmatch(fname, glob):
                continue
            fpath = Path(dirpath) / fname
            try:
                if not _inside(root, fpath):
                    continue
                text = _read(fpath)
            except (OSError, ValueError):
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if needle in line.lower():
                    matches.append(
                        {
                            "path": fpath.relative_to(root).as_posix(),
                            "line": idx,
                            "text": line.strip()[:240],
                        }
                    )
                    if len(matches) >= max_matches:
                        return json.dumps(
                            {
                                "query": query,
                                "count": len(matches),
                                "truncated": True,
                                "matches": matches,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )

    return json.dumps(
        {
            "query": query,
            "count": len(matches),
            "truncated": False,
            "matches": matches,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def check_workspace(workdir: str, include_diff_stat: bool = True) -> str:
    """检查目标工作区的 git status 和 diff 摘要，用于收活验收。"""
    root = _resolve_workdir(workdir)
    result = {
        "workdir": str(root) if _expose() else ".",
        "git_status": _run_git(root, ["status", "--short"]),
    }
    if include_diff_stat:
        result["git_diff_stat"] = _run_git(root, ["diff", "--stat"])
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def read_report(workdir: str, relative_path: str) -> str:
    """兼容旧版：读取工作区内的完整报告文件 (UTF-8)。"""
    root = _resolve_workdir(workdir)
    target = _safe_join(root, relative_path)
    if not target.exists():
        raise FileNotFoundError("文件不存在")
    return _read(target)


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def _http_app(secret: str, mode: str):
    if mode not in ("header", "path", "both"):
        raise ValueError("Invalid WLM_AUTH_MODE")
    if len(secret) < 16 or not re.fullmatch(r"[!-~]+", secret):
        raise ValueError("WLM_SECRET must contain at least 16 printable ASCII characters")
    if mode != "header" and not re.fullmatch(r"[A-Za-z0-9._~-]+", secret):
        raise ValueError("Path tokens must be URL-safe")
    token = secret.encode()
    mcp.settings.streamable_http_path = "/mcp"
    app = mcp.streamable_http_app()

    async def authenticated(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        path = scope["path"]
        public = path == "/healthz" and os.getenv("WLM_PUBLIC_HEALTHZ") == "1"
        headers = dict(scope["headers"])
        header_ok = (hmac.compare_digest(headers.get(b"authorization", b""), b"Bearer " + token)
                     or hmac.compare_digest(headers.get(b"x-wlm-token", b""), token))
        if mode != "header" and hmac.compare_digest(path.encode(), b"/mcp/" + token):
            scope = dict(scope, path="/mcp", raw_path=b"/mcp")
        elif not public and not (header_ok and (mode != "path" or path == "/healthz")):
            return await JSONResponse({"error": "Unauthorized"}, status_code=401)(scope, receive, send)
        await app(scope, receive, send)

    return authenticated


def main() -> None:
    parser = argparse.ArgumentParser(description="web-leader-mcp MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="stdio 用于本地客户端，http 用于本机 HTTP",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47800)
    args = parser.parse_args()
    if args.host != "127.0.0.1" or not 1 <= args.port <= 65535:
        parser.error("Only 127.0.0.1 and ports 1..65535 are supported")

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return

    import uvicorn

    mode = os.getenv("WLM_AUTH_MODE", "header")
    secret = _get_or_create_secret()
    app = _http_app(secret, mode)
    runtime = dict(pid=os.getpid(), host=args.host, port=args.port,
                   auth_mode=mode, started_at=_now_iso())
    try:
        RUNTIME_FILE.write_text(json.dumps(runtime, indent=2), encoding="utf-8")
        print(f"HTTP auth={mode}, secret length={len(secret)}", file=sys.stderr)
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    finally:
        try:
            if json.loads(RUNTIME_FILE.read_text(encoding="utf-8")) == runtime:
                RUNTIME_FILE.unlink()
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    main()
