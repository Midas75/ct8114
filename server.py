"""基于 FastAPI 的 clang-tidy (gjb8114) 分析服务.

工作流程:
    1. 前端通过 ``multipart/form-data`` 上传一个或多个 C/C++ 源文件;
    2. 后端为本次请求生成 UUID, 在系统临时目录下建立专用工作目录;
    3. 把上传的文件落盘到该目录, 调用 ``clang-tidy`` 并指定
       ``-export-fixes=fixes.yaml``;
    4. 解析生成的 YAML, 把诊断结果以 JSON 返回前端;
    5. 清理临时目录 (可通过 ``?keep=true`` 关闭, 便于调试).

启动方式::

    uvicorn server:app --host 0.0.0.0 --port 8000 --reload
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from fixes_parser import parse_fixes_file


STATIC_DIR = Path(__file__).resolve().parent / "static"


CLANG_TIDY_BIN = os.environ.get("CLANG_TIDY_BIN", "clang-tidy")
GJB_PLUGIN_PATH = os.environ.get(
    "GJB_PLUGIN_PATH",
    "/usr/local/lib/libclang-tidy-gjb8114.so",
)
CHECKS = os.environ.get("CLANG_TIDY_CHECKS", "-*,gjb8114-*")

# 限制上传文件总大小, 防止滥用 (默认 5MB)
MAX_TOTAL_BYTES = int(os.environ.get("MAX_TOTAL_BYTES", str(5 * 1024 * 1024)))
ALLOWED_SUFFIXES = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hxx"}


app = FastAPI(title="GJB8114 clang-tidy Service")

# 允许跨域, 方便前端独立部署调试
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _safe_filename(name: str) -> str:
    """剥离路径分隔符, 防止前端伪造路径写出工作目录."""

    base = os.path.basename(name or "")
    if not base or base in {".", ".."}:
        raise HTTPException(status_code=400, detail=f"非法文件名: {name!r}")
    return base


def _validate_suffix(name: str) -> None:
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {name!r} (允许: {sorted(ALLOWED_SUFFIXES)})",
        )


def _run_clang_tidy(workdir: Path, target_files: List[Path]) -> subprocess.CompletedProcess:
    fixes_path = workdir / "fixes.yaml"
    cmd = [
        CLANG_TIDY_BIN,
        *[str(p.relative_to(workdir)) for p in target_files],
        f"-checks={CHECKS}",
        f"-load={GJB_PLUGIN_PATH}",
        f"-export-fixes={fixes_path.name}",
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(workdir),
            timeout=120,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"未找到 clang-tidy 可执行文件: {CLANG_TIDY_BIN}",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="clang-tidy 执行超时") from exc
    return result


# 挂载静态站点 (HTML/CSS/JS), 与后端 API 共享同源, 避免 CORS 与额外部署
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


@app.get("/", include_in_schema=False)
def index() -> RedirectResponse:
    """根路径重定向到静态首页 (static/index.html)."""

    return RedirectResponse(url="/static/index.html")


@app.post("/analyze")
async def analyze(
    files: List[UploadFile] = File(..., description="待分析的 C/C++ 源文件"),
    keep: bool = Query(False, description="调试用: 保留服务端临时目录"),
    entry: Optional[str] = Query(
        None,
        description="指定主分析入口文件名 (默认: 上传的所有 .c/.cc/.cpp/.cxx)",
    ),
) -> JSONResponse:
    if not files:
        raise HTTPException(status_code=400, detail="未收到任何文件")

    request_id = str(uuid.uuid4())
    base_tmp = Path(tempfile.gettempdir()) / "ct8114"
    base_tmp.mkdir(parents=True, exist_ok=True)
    workdir = base_tmp / request_id
    workdir.mkdir(parents=True, exist_ok=False)

    saved_paths: List[Path] = []
    total_bytes = 0
    try:
        for uf in files:
            name = _safe_filename(uf.filename or "")
            _validate_suffix(name)
            dest = workdir / name
            content = await uf.read()
            total_bytes += len(content)
            if total_bytes > MAX_TOTAL_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"上传文件总大小超过限制 ({MAX_TOTAL_BYTES} bytes)",
                )
            dest.write_bytes(content)
            saved_paths.append(dest)

        if entry is not None:
            entry_name = _safe_filename(entry)
            target_files = [workdir / entry_name]
            if not target_files[0].exists():
                raise HTTPException(
                    status_code=400,
                    detail=f"指定的 entry 文件 {entry_name!r} 未在上传列表中",
                )
        else:
            # 默认分析所有源文件 (.c / .cc / .cpp / .cxx), 头文件作为依赖落盘
            source_suffixes = {".c", ".cc", ".cpp", ".cxx"}
            target_files = [
                p for p in saved_paths if p.suffix.lower() in source_suffixes
            ]
            if not target_files:
                raise HTTPException(
                    status_code=400,
                    detail="上传的文件中没有可分析的源文件 (.c/.cc/.cpp/.cxx)",
                )

        proc = _run_clang_tidy(workdir, target_files)
        fixes_path = workdir / "fixes.yaml"

        # clang-tidy 的 YAML 中记录的是工作目录内的绝对路径,
        # 把它映射回临时目录, 解析器才能读取源文件以补全行列号.
        path_remap = {
            str(workdir): str(workdir),
            f"/{workdir.name}": str(workdir),
        }

        if fixes_path.exists() and fixes_path.stat().st_size > 0:
            report = parse_fixes_file(fixes_path, path_remap=path_remap).to_dict()
        else:
            report = {
                "main_source_file": "",
                "diagnostics": [],
                "summary": {"total": 0, "by_check": {}, "by_level": {}},
            }

        payload = {
            "request_id": request_id,
            "workdir": str(workdir) if keep else None,
            "command": {
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            },
            "report": report,
        }
        return JSONResponse(payload)
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}
