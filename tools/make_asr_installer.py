#!/usr/bin/env python3
"""构建「FoloPassport 识别引擎」安装器（Inno Setup 6）。

用法（项目根目录）：
  .venv\\Scripts\\python.exe tools\\make_asr_installer.py --variant tiny
  .venv\\Scripts\\python.exe tools\\make_asr_installer.py --variant both
  .venv\\Scripts\\python.exe tools\\make_asr_installer.py --variant full --whisper-dir D:\\whisper --out-dir release

需要本机已安装 whisper.cpp 工具目录（默认取环境变量 WHISPER_DIR，否则 D:\\whisper），
其中包含 bin\\Release（CPU）与 cuda\\Release（CUDA 完整版）子目录。
产物默认输出到 <仓库根>/release：
  FoloPassport-ASR-Setup-<版本>.exe        极小安装器（仅 CPU 工具，模型与 CUDA 按需下载）
  FoloPassport-ASR-CUDA-Setup-<版本>.exe   完整安装器（额外内置 CUDA 加速组件）

安装器只携带识别工具（whisper-cli / whisper-server / DLL / test_tts.wav / manifest），
不携带模型；模型与 CUDA 组件由客户端「设置 → 模型与加速组件」按需下载或复用本地已有文件。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TOOL_DIR = ROOT / "tools" / "pc_badge"
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

import asr_assets  # noqa: E402

WHISPER = Path(os.environ.get("WHISPER_DIR") or r"D:\whisper")
BUILD_DIR = ROOT / "build" / "asr_installer"
STAGE_DIR = BUILD_DIR / "stage"
RELEASE_DIR = ROOT / "release"
ICON = TOOL_DIR / "assets" / "badge_app.ico"
APP_ID_GUID = "B6F0F0A2-5B92-4A0D-9E7A-3C6B1A7E9F10"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_iscc() -> Path:
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    candidates.extend([
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ])
    which = shutil.which("ISCC.exe") or shutil.which("iscc")
    if which:
        candidates.append(Path(which))
    for cand in candidates:
        if cand.is_file():
            return cand
    raise SystemExit(
        "未找到 Inno Setup 编译器 ISCC.exe。请先安装 Inno Setup 6：\n"
        "  winget install --id JRSoftware.InnoSetup -e"
    )


def readme_text() -> str:
    models = "\n".join(
        f"- {item['title']}（`{item['filename']}`，{asr_assets.format_size(item['size'])}）"
        for item in asr_assets.MODELS
    )
    cuda = asr_assets.CUDA_COMPONENT
    return f"""# FoloPassport 识别引擎（v{asr_assets.INSTALLER_VERSION}）

默认安装目录：`%LOCALAPPDATA%\\FoloPassport\\ASR`

## 包含内容

- `bin\\Release\\`：CPU 版 whisper-cli.exe、whisper-server.exe 及依赖 DLL
- `test_tts.wav`：测试识别音频
- `models\\`：模型目录（初始为空，模型按需下载或导入）
- `manifest.json`：版本与模型/组件下载源清单
- 仅「CUDA 完整版安装器」额外包含：`cuda\\Release\\`（whisper.cpp CUDA 12.4 工具与 DLL）

## 模型与 CUDA 加速组件

安装器不包含模型（约 729 MB），由客户端按需下载：

- 打开「FoloPassport 工牌与语音」客户端 →「设置」→「模型与加速组件」
- 预置模型（可自动检测并复用本机已有同名模型，例如 `D:\\whisper\\models`）：
{models}
- 模型下载到 `%LOCALAPPDATA%\\FoloPassport\\ASR\\models`，支持断点续传与 SHA-256 校验
- CUDA 加速组件：{cuda['title']}，{cuda['note']}；来源为 whisper.cpp 官方 GitHub Release
  （{cuda['version']}，SHA-256 校验），可在客户端「下载安装」或选择本地 ZIP 安装
- 也可点击「自动检测本地识别工具」让客户端自动填写识别命令并启用常驻服务

## 环境变量与注册表

- 用户环境变量 `WHISPER_DIR` 指向本安装目录（安装时勾选）
- 注册表 `HKCU\\Software\\FoloPassport\\ASR\\InstallDir`

## 卸载

- 通过「设置 → 应用」或开始菜单卸载
- `models\\` 中自行下载/导入的模型默认保留；如不需要请手动删除
- 卸载会移除安装的识别工具、注册表项与 `WHISPER_DIR` 环境变量

## 许可

- whisper.cpp 为 MIT 许可
- 模型权重请遵守各自官方发布页的许可说明；本安装器不附带模型文件
"""


def prepare_stage() -> Path:
    cpu_src = WHISPER / "bin" / "Release"
    wav_src = WHISPER / "test_tts.wav"
    if not (cpu_src / "whisper-cli.exe").is_file():
        raise SystemExit(f"缺少 CPU 识别工具：{cpu_src / 'whisper-cli.exe'}")
    if not wav_src.is_file():
        raise SystemExit(f"缺少测试音频：{wav_src}")
    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copytree(cpu_src, STAGE_DIR / "bin" / "Release")
    shutil.copy2(wav_src, STAGE_DIR / "test_tts.wav")
    (STAGE_DIR / "manifest.json").write_text(
        json.dumps(asr_assets.build_manifest(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (STAGE_DIR / "README_ASR.md").write_text(readme_text(), encoding="utf-8")
    return STAGE_DIR


ISS_TEMPLATE = r'''#define MyAppName "FoloPassport 识别引擎"
#define MyAppVersion "@@VERSION@@"
#define MyAppPublisher "FoloPassport"

[Setup]
AppId={{@@GUID@@}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\FoloPassport\ASR
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=@@OUTDIR@@
OutputBaseFilename=@@BASENAME@@
Compression=@@COMPRESSION@@
SolidCompression=yes
WizardStyle=modern
SetupIconFile=@@ICON@@
UninstallDisplayIcon={app}\bin\Release\whisper-cli.exe
ChangesEnvironment=yes
ShowLanguageDialog=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "env"; Description: "设置用户环境变量 WHISPER_DIR（推荐，客户端自动检测使用）"; GroupDescription: "环境变量："; Flags: checkedonce

[Files]
Source: "@@STAGE@@\bin\Release\*"; DestDir: "{app}\bin\Release"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "@@STAGE@@\test_tts.wav"; DestDir: "{app}"; Flags: ignoreversion
Source: "@@STAGE@@\manifest.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "@@STAGE@@\README_ASR.md"; DestDir: "{app}"; Flags: ignoreversion
@@CUDA_FILES@@

[Dirs]
Name: "{app}\models"

[Registry]
Root: HKCU; Subkey: "Software\FoloPassport\ASR"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\FoloPassport\ASR"; ValueType: string; ValueName: "Version"; ValueData: "{#MyAppVersion}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "WHISPER_DIR"; ValueData: "{app}"; Tasks: env; Flags: uninsdeletevalue

[Icons]
Name: "{group}\卸载 FoloPassport 识别引擎"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\README_ASR.md"; Description: "查看识别引擎说明"; Flags: postinstall shellexec skipifsilent
'''


def build_variant(iscc: Path, variant: str, out_dir: Path) -> Path:
    if variant == "full":
        cuda_src = WHISPER / "cuda" / "Release"
        if not (cuda_src / "whisper-cli.exe").is_file():
            raise SystemExit(f"缺少 CUDA 识别工具：{cuda_src / 'whisper-cli.exe'}")
        cuda_files = (
            f'Source: "{cuda_src}\\*"; DestDir: "{{app}}\\cuda\\Release"; '
            "Flags: ignoreversion recursesubdirs createallsubdirs"
        )
        basename = f"FoloPassport-ASR-CUDA-Setup-{asr_assets.INSTALLER_VERSION}"
        compression = "lzma2/fast"
    else:
        cuda_files = "; 极小安装器：不含 CUDA 组件（客户端按需下载）"
        basename = f"FoloPassport-ASR-Setup-{asr_assets.INSTALLER_VERSION}"
        compression = "lzma2/max"
    script = (
        ISS_TEMPLATE
        .replace("@@VERSION@@", asr_assets.INSTALLER_VERSION)
        .replace("@@GUID@@", APP_ID_GUID)
        .replace("@@OUTDIR@@", str(out_dir))
        .replace("@@BASENAME@@", basename)
        .replace("@@COMPRESSION@@", compression)
        .replace("@@ICON@@", str(ICON))
        .replace("@@STAGE@@", str(STAGE_DIR))
        .replace("@@CUDA_FILES@@", cuda_files)
    )
    iss_path = BUILD_DIR / f"installer_{variant}.iss"
    iss_path.write_text(script, encoding="utf-8-sig")
    print(f"[installer] {variant}: {iss_path}", flush=True)
    proc = subprocess.run([str(iscc), str(iss_path)])
    if proc.returncode != 0:
        raise SystemExit(f"Inno Setup 编译失败（退出码 {proc.returncode}）")
    exe = out_dir / f"{basename}.exe"
    if not exe.is_file():
        raise SystemExit(f"未找到安装器产物：{exe}")
    print(f"[installer] 产物: {exe} ({exe.stat().st_size} 字节)", flush=True)
    print(f"[installer] SHA-256: {sha256_file(exe)}", flush=True)
    return exe


def main() -> int:
    global WHISPER
    parser = argparse.ArgumentParser(description="构建 FoloPassport 识别引擎安装器")
    parser.add_argument("--variant", choices=("tiny", "full", "both"), default="both")
    parser.add_argument("--out-dir", default=str(RELEASE_DIR))
    parser.add_argument("--whisper-dir", default=str(WHISPER),
                        help="whisper.cpp 工具目录（含 bin\\\\Release 与 cuda\\\\Release）")
    args = parser.parse_args()
    WHISPER = Path(args.whisper_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    iscc = find_iscc()
    prepare_stage()
    if args.variant in ("tiny", "both"):
        build_variant(iscc, "tiny", out_dir)
    if args.variant in ("full", "both"):
        build_variant(iscc, "full", out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
