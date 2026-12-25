"""识别引擎资产管理：模型/CUDA 组件下载、断点续传、校验、解压与复用。

不依赖 tkinter；GUI 在后台线程中调用这些函数，并通过 progress 回调上报进度。
progress 回调签名为 ``progress(done: int, total: int, stage: str)``：
stage 取值 "download" / "verify" / "extract" / "copy"。
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import asr_assets
import settings as badge_settings

CHUNK = 256 * 1024
USER_AGENT = "FoloPassport-ASR/1.0"


class AsrManagerError(RuntimeError):
    """识别资产管理失败。"""


class DownloadCancelled(AsrManagerError):
    """用户取消下载/解压。"""


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("已取消")


def _emit(progress, done: int, total: int, stage: str) -> None:
    if progress is not None:
        try:
            progress(int(done), int(total or 0), stage)
        except Exception:  # noqa: BLE001
            pass


def sha256_file(path, progress=None, cancel_event=None, stage: str = "verify") -> str:
    """流式计算文件 SHA-256，可取消并上报进度。"""
    path = Path(path)
    total = path.stat().st_size if path.is_file() else 0
    digest = hashlib.sha256()
    done = 0
    _emit(progress, 0, total, stage)
    with open(path, "rb") as f:
        while True:
            _check_cancel(cancel_event)
            chunk = f.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            done += len(chunk)
            _emit(progress, done, total, stage)
    return digest.hexdigest()


def _download_once(url: str, part: Path, expected_size: int, progress,
                   cancel_event, timeout: float) -> None:
    existing = part.stat().st_size if part.is_file() else 0
    if expected_size:
        if existing == expected_size:
            return
        if existing > expected_size:
            part.unlink(missing_ok=True)
            existing = 0
    headers = {"User-Agent": USER_AGENT}
    if existing:
        headers["Range"] = f"bytes={existing}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing:
            part.unlink(missing_ok=True)
            raise AsrManagerError("续传范围无效，将重新下载") from exc
        raise
    with response:
        status = int(getattr(response, "status", None) or response.getcode() or 200)
        if status != 206:
            # 服务端不支持或忽略了 Range，需要从头下载
            existing = 0
        total = int(expected_size or 0)
        content_range = response.headers.get("Content-Range", "")
        if content_range and "/" in content_range:
            try:
                total = int(content_range.rsplit("/", 1)[1])
            except (TypeError, ValueError):
                pass
        if not total:
            length = response.headers.get("Content-Length")
            if length and str(length).isdigit():
                total = existing + int(length)
        mode = "ab" if existing > 0 and status == 206 else "wb"
        if mode == "wb":
            existing = 0
        done = existing
        _emit(progress, done, total, "download")
        with open(part, mode) as out:
            while True:
                _check_cancel(cancel_event)
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                _emit(progress, done, total, "download")
        if total and done < total:
            raise AsrManagerError(f"连接提前结束（已下载 {done}/{total} 字节）")


def download_file(sources, dest, expected_sha256: str = "", expected_size: int = 0,
                  progress=None, cancel_event=None, timeout: float = 30,
                  max_retries: int = 3, retry_delay: float = 0.5) -> dict:
    """下载到 dest（带 .part 断点续传与 SHA-256 校验）；按顺序尝试多个来源。"""
    urls = [sources] if isinstance(sources, str) else [u for u in (sources or []) if u]
    if not urls:
        raise AsrManagerError("没有可用的下载地址")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    for url in urls:
        downloaded = False
        for attempt in range(1, max(1, int(max_retries)) + 1):
            _check_cancel(cancel_event)
            try:
                _download_once(url, part, int(expected_size or 0), progress,
                               cancel_event, timeout)
                downloaded = True
                break
            except DownloadCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {exc}")
                _check_cancel(cancel_event)
                if attempt < max_retries and retry_delay:
                    time.sleep(retry_delay)
        if not downloaded:
            continue
        size = part.stat().st_size if part.is_file() else 0
        if expected_size and size != int(expected_size):
            part.unlink(missing_ok=True)
            errors.append(f"大小不匹配: {size} != {expected_size}")
            continue
        digest = ""
        if expected_sha256:
            digest = sha256_file(part, progress, cancel_event, "verify")
            if digest.lower() != str(expected_sha256).lower():
                part.unlink(missing_ok=True)
                errors.append("SHA-256 校验失败")
                continue
        os.replace(part, dest)
        return {"path": str(dest), "size": size, "sha256": digest}
    detail = "；".join(errors[-3:]) if errors else "未知错误"
    raise AsrManagerError("下载失败：" + detail)


# ---------------------------------------------------------------------------
# 目录定位与状态
# ---------------------------------------------------------------------------

def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def _command_argv(command) -> list[str]:
    if not command:
        return []
    try:
        import asr
        return asr._command_argv(command)
    except Exception:  # noqa: BLE001
        return []


def active_model_path(command) -> str:
    """从 asr.command 解析当前模型路径（-m/--model 后的值）。"""
    argv = _command_argv(command)
    if not argv:
        return ""
    try:
        import asr
        value = asr._arg_value(argv, ("-m", "--model"), "")
        return str(value or "")
    except Exception:  # noqa: BLE001
        return ""


def _whisper_dir_from_command(command) -> Path | None:
    argv = _command_argv(command)
    if not argv:
        return None
    cli = Path(argv[0])
    for parent in cli.parents:
        if any((parent / name).is_dir() for name in ("models", "bin", "cuda")):
            return parent
    return cli.parent if str(cli) else None


def engine_installed(whisper_dir) -> bool:
    """目录中是否存在可用的 whisper-cli（CPU 或 CUDA 任一）。"""
    try:
        gpu_cli, cpu_cli = badge_settings._find_cli(Path(whisper_dir))
    except Exception:  # noqa: BLE001
        return False
    return gpu_cli is not None or cpu_cli is not None


def resolve_whisper_dir(search_roots=None, command="", include_system_dirs: bool = True) -> Path:
    """确定当前的识别引擎目录：优先当前命令指向的目录，其次自动探测/安装目录。"""
    from_cmd = _whisper_dir_from_command(command)
    if from_cmd is not None:
        return from_cmd
    if include_system_dirs:
        try:
            result = badge_settings.detect_local_asr(
                search_roots=search_roots, gpu_available=False
            )
        except Exception:  # noqa: BLE001
            result = {}
        if result.get("found") and result.get("whisper_dir"):
            return Path(result["whisper_dir"])
        try:
            candidates = badge_settings._candidate_tool_dirs(search_roots)
        except Exception:  # noqa: BLE001
            candidates = []
        for cand in candidates:
            if engine_installed(cand):
                return cand
    for cand in asr_assets.install_dir_candidates():
        if Path(cand).is_dir():
            return Path(cand)
    return asr_assets.default_install_dir()


def models_dir(whisper_dir) -> Path:
    return Path(whisper_dir) / "models"


def model_statuses(whisper_dir=None, active_model: str = "", extra_dirs=None,
                   include_system_dirs: bool = True, search_roots=None) -> list[dict]:
    """返回预置模型的安装状态（检查引擎目录、安装目录与已有本地目录）。"""
    search_dirs: list[Path] = []
    wd = Path(whisper_dir) if whisper_dir else None
    if wd is not None:
        search_dirs.extend([wd / "models", wd, wd / "bin" / "Release", wd / "cuda" / "Release"])
    if include_system_dirs:
        try:
            roots = list(badge_settings._candidate_tool_dirs(search_roots))
        except Exception:  # noqa: BLE001
            roots = []
        roots.extend(asr_assets.install_dir_candidates())
        for cand in roots:
            search_dirs.extend([cand / "models", cand])
    if extra_dirs:
        search_dirs.extend(Path(d) for d in extra_dirs)
    dirs: list[Path] = []
    for d in search_dirs:
        try:
            if d.is_dir() and d not in dirs:
                dirs.append(d)
        except OSError:
            continue
    engine_models_dir = models_dir(wd).resolve() if wd is not None else None
    active_resolved = ""
    if active_model:
        try:
            active_resolved = str(Path(active_model).resolve())
        except OSError:
            active_resolved = str(active_model)
    statuses: list[dict] = []
    for entry in asr_assets.MODELS:
        found: Path | None = None
        for folder in dirs:
            candidate = folder / entry["filename"]
            if candidate.is_file():
                found = candidate
                break
        item = dict(entry)
        item["installed"] = found is not None
        item["path"] = str(found) if found is not None else ""
        if found is not None:
            try:
                stat = found.stat()
                item["size_ok"] = stat.st_size == entry["size"]
                item["actual_size"] = stat.st_size
                resolved = found.resolve()
                item["in_engine_dir"] = bool(
                    engine_models_dir is not None and resolved.parent == engine_models_dir
                )
                item["active"] = bool(
                    active_resolved and str(resolved) == active_resolved
                )
            except OSError:
                item["size_ok"] = False
                item["in_engine_dir"] = False
                item["active"] = False
        else:
            item["size_ok"] = False
            item["in_engine_dir"] = False
            item["active"] = False
        statuses.append(item)
    return statuses


def cuda_status(whisper_dir) -> dict:
    """检查 CUDA 加速组件是否已安装到识别引擎目录。"""
    wd = Path(whisper_dir)
    target = wd / "cuda" / "Release"
    cli = target / "whisper-cli.exe"
    if not cli.is_file():
        try:
            gpu_cli, _cpu = badge_settings._find_cli(wd)
        except Exception:  # noqa: BLE001
            gpu_cli = None
        if gpu_cli is not None:
            try:
                inside = gpu_cli.resolve().is_relative_to(wd.resolve())
            except (AttributeError, OSError, ValueError):
                inside = False
            if inside:
                cli = gpu_cli
                target = gpu_cli.parent
    installed = cli.is_file() and (target / "ggml-cuda.dll").is_file()
    version = ""
    if installed:
        version = "本地已有 CUDA 版本"
        marker = wd / "cuda" / "component.json"
        if marker.is_file():
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
                version = str(data.get("version") or data.get("release") or version)
            except (OSError, ValueError):
                pass
    return {
        "installed": installed,
        "dir": str(target),
        "cli": str(cli),
        "version": version,
        "title": asr_assets.CUDA_COMPONENT["title"],
        "size": asr_assets.CUDA_COMPONENT["size"],
        "note": asr_assets.CUDA_COMPONENT["note"],
    }


def select_command(whisper_dir, model_path, prefer_gpu=None, gpu_available=None) -> dict:
    """根据模型路径与 GPU 可用性生成 asr.command。"""
    wd = Path(whisper_dir)
    model = Path(model_path)
    if not model.is_file():
        raise AsrManagerError(f"模型文件不存在：{model}")
    try:
        gpu_cli, cpu_cli = badge_settings._find_cli(wd)
    except Exception:  # noqa: BLE001
        gpu_cli, cpu_cli = None, None
    if gpu_cli is None and cpu_cli is None:
        raise AsrManagerError(f"未在 {wd} 找到 whisper-cli.exe，请先安装识别引擎")
    if gpu_available is None:
        gpu_available = bool(badge_settings._gpu_available())
    want_gpu = bool(gpu_available) if prefer_gpu is None else bool(prefer_gpu)
    if want_gpu and gpu_cli is not None:
        variant, cli = "cuda", gpu_cli
    elif cpu_cli is not None:
        variant, cli = "cpu", cpu_cli
    else:
        variant, cli = "cuda", gpu_cli
    command = badge_settings._build_asr_command(cli, model, variant)
    return {
        "variant": variant,
        "cli": str(cli),
        "model": str(model),
        "command": command,
    }


# ---------------------------------------------------------------------------
# 模型下载 / 导入 / 删除
# ---------------------------------------------------------------------------

def download_model(model_id: str, whisper_dir, progress=None, cancel_event=None,
                   retry_delay: float = 0.5) -> dict:
    """下载预置模型到 <whisper_dir>/models；已存在且校验通过时直接跳过。"""
    entry = asr_assets.model_entry(model_id)
    if entry is None:
        raise AsrManagerError(f"未知模型：{model_id}")
    models = models_dir(whisper_dir)
    models.mkdir(parents=True, exist_ok=True)
    dest = models / entry["filename"]
    if dest.is_file():
        if dest.stat().st_size == entry["size"]:
            digest = sha256_file(dest, progress, cancel_event, "verify")
            if digest.lower() == entry["sha256"].lower():
                return {"path": str(dest), "size": entry["size"],
                        "sha256": digest, "skipped": True}
        raise AsrManagerError(
            f"目标位置已存在校验不一致的模型文件，请先删除后再下载：{dest}"
        )
    result = download_file(
        entry["sources"], dest, entry["sha256"], entry["size"],
        progress=progress, cancel_event=cancel_event, retry_delay=retry_delay,
    )
    result["skipped"] = False
    return result


def import_model(src, whisper_dir, progress=None, cancel_event=None) -> dict:
    """把本地 ggml 模型文件复制到 <whisper_dir>/models。"""
    src = Path(src)
    if not src.is_file():
        raise AsrManagerError(f"模型文件不存在：{src}")
    target_dir = models_dir(whisper_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / src.name
    try:
        if dest.resolve() == src.resolve():
            return {"path": str(dest), "skipped": True, "size": src.stat().st_size}
    except OSError:
        pass
    total = src.stat().st_size
    if dest.is_file() and dest.stat().st_size == total:
        return {"path": str(dest), "skipped": True, "size": total}
    part = dest.with_name(dest.name + ".part")
    done = 0
    _emit(progress, 0, total, "copy")
    with open(src, "rb") as fin, open(part, "wb") as fout:
        while True:
            _check_cancel(cancel_event)
            chunk = fin.read(CHUNK)
            if not chunk:
                break
            fout.write(chunk)
            done += len(chunk)
            _emit(progress, done, total, "copy")
    os.replace(part, dest)
    return {"path": str(dest), "skipped": False, "size": total}


def delete_model(whisper_dir, model_path) -> bool:
    """只允许删除 <whisper_dir>/models 下的模型，避免误删共享目录。"""
    models_root = models_dir(whisper_dir).resolve()
    path = Path(model_path)
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise AsrManagerError(str(exc)) from exc
    if resolved.parent != models_root:
        raise AsrManagerError(f"该模型位于共享目录，未删除：{path}")
    if not path.is_file():
        return False
    path.unlink()
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)
    return True


# ---------------------------------------------------------------------------
# CUDA 组件下载与解压
# ---------------------------------------------------------------------------

def extract_cuda_zip(zip_path, dest_dir, progress=None, cancel_event=None) -> list[str]:
    """从官方 CUDA 压缩包中解出 whisper-cli.exe 同目录下的全部文件。

    先解压到同级的临时目录，完整校验通过后再替换目标目录，
    避免取消或失败时留下“看似已安装但不完整”的 cuda/Release。
    """
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir)
    if not zip_path.is_file():
        raise AsrManagerError(f"压缩包不存在：{zip_path}")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = dest_dir.parent / (dest_dir.name + ".extracting")
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    stage_root = stage_dir.resolve()
    extracted: list[str] = []
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if not infos:
                raise AsrManagerError("CUDA 组件包为空")
            cli_info = next(
                (info for info in infos
                 if posixpath.basename(info.filename).lower() == "whisper-cli.exe"),
                None,
            )
            if cli_info is None:
                raise AsrManagerError("CUDA 组件包中未找到 whisper-cli.exe")
            prefix = posixpath.dirname(cli_info.filename)
            selected = [info for info in infos if posixpath.dirname(info.filename) == prefix]
            total = sum(max(0, info.file_size) for info in selected)
            done = 0
            for info in selected:
                _check_cancel(cancel_event)
                name = posixpath.basename(info.filename.rstrip("/"))
                if not name or name in (".", ".."):
                    continue
                target = stage_dir / name
                try:
                    target_res = target.resolve()
                except OSError as exc:
                    raise AsrManagerError(str(exc)) from exc
                if target_res.parent != stage_root:
                    raise AsrManagerError(f"压缩包包含非法路径：{info.filename}")
                part = target.with_name(target.name + ".part")
                with zf.open(info, "r") as src, open(part, "wb") as out:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            out.close()
                            part.unlink(missing_ok=True)
                            raise DownloadCancelled("已取消解压")
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        _emit(progress, done, total, "extract")
                os.replace(part, target)
                extracted.append(name)
        lower_names = {name.lower() for name in extracted}
        if "whisper-cli.exe" not in lower_names:
            raise AsrManagerError("CUDA 组件包解压后缺少 whisper-cli.exe")
        if not any(name.startswith("ggml-cuda") for name in lower_names):
            raise AsrManagerError("CUDA 组件包解压后缺少 ggml-cuda DLL")
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        os.replace(stage_dir, dest_dir)
        return extracted
    except BaseException:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def install_cuda(whisper_dir, progress=None, cancel_event=None, local_zip=None,
                 dest_dir=None, component=None, retry_delay: float = 0.5) -> dict:
    """下载（或使用本地 zip）并安装 CUDA 加速组件。"""
    comp = dict(component or asr_assets.CUDA_COMPONENT)
    wd = Path(whisper_dir)
    wd.mkdir(parents=True, exist_ok=True)
    target = Path(dest_dir) if dest_dir else (wd / "cuda" / "Release")
    downloaded = False
    if local_zip:
        zip_path = Path(local_zip)
        if not zip_path.is_file():
            raise AsrManagerError(f"压缩包不存在：{zip_path}")
        size = zip_path.stat().st_size
        if comp.get("size") and size != int(comp["size"]):
            raise AsrManagerError(
                f"CUDA 组件包大小不匹配（{size} != {comp['size']}）"
            )
        _emit(progress, 0, size, "verify")
        digest = sha256_file(zip_path, progress, cancel_event, "verify")
        if comp.get("sha256") and digest.lower() != str(comp["sha256"]).lower():
            raise AsrManagerError("CUDA 组件包 SHA-256 校验失败")
    else:
        zip_path = wd / "downloads" / comp["filename"]
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        if zip_path.is_file():
            if comp.get("size") and zip_path.stat().st_size != int(comp["size"]):
                zip_path.unlink(missing_ok=True)
            else:
                digest = sha256_file(zip_path, progress, cancel_event, "verify")
                if comp.get("sha256") and digest.lower() != str(comp["sha256"]).lower():
                    zip_path.unlink(missing_ok=True)
        if not zip_path.is_file():
            download_file(
                comp.get("urls") or [], zip_path, comp.get("sha256", ""),
                int(comp.get("size") or 0), progress=progress,
                cancel_event=cancel_event, retry_delay=retry_delay,
            )
            downloaded = True
    extract_cuda_zip(zip_path, target, progress=progress, cancel_event=cancel_event)
    marker = wd / "cuda" / "component.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "id": comp.get("id", ""),
                "version": comp.get("version", ""),
                "release": comp.get("release", ""),
                "sha256": comp.get("sha256", ""),
                "dir": str(target),
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    if downloaded:
        zip_path.unlink(missing_ok=True)
    return {
        "dir": str(target),
        "cli": str(target / "whisper-cli.exe"),
        "version": comp.get("version", ""),
        "downloaded": downloaded,
    }


def copy_tree_progress(src_dir, dest_dir, progress=None, cancel_event=None) -> int:
    """辅助：带进度复制目录（目前用于测试/本地场景，保持简单）。"""
    src_dir = Path(src_dir)
    dest_dir = Path(dest_dir)
    files = [p for p in src_dir.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    done = 0
    for path in files:
        _check_cancel(cancel_event)
        rel = path.relative_to(src_dir)
        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "rb") as fin, open(target, "wb") as fout:
            while True:
                chunk = fin.read(CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                done += len(chunk)
                _emit(progress, done, total, "copy")
    return len(files)
