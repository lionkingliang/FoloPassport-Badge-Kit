#!/usr/bin/env python3
"""打包用 esptool 命令行助手：主客户端在冻结模式下通过它调用 esptool 烧录固件。"""

from __future__ import annotations

import sys


def _stub_data_selfcheck() -> int:
    """检查打包后的 esptool 是否带上烧录所需的 stub JSON 数据。"""
    import esptool

    from pathlib import Path

    base = Path(esptool.__file__).resolve().parent
    for sub in ("2", "1"):
        candidate = base / "targets" / "stub_flasher" / sub / "esp32c3.json"
        if candidate.is_file():
            sys.stdout.write(f"stub data OK ({sub}/esp32c3.json)\n")
            return 0
    sys.stderr.write("esptool stub 数据缺失: targets/stub_flasher/*/esp32c3.json\n")
    return 1


def main() -> int:
    try:
        import esptool
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"无法加载 esptool: {exc}\n")
        return 1
    if sys.argv[1:2] == ["--selfcheck"]:
        try:
            return _stub_data_selfcheck()
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"esptool 自检失败: {exc}\n")
            return 1
    try:
        result = esptool.main(sys.argv[1:])
        return int(result) if isinstance(result, int) else 0
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"esptool 错误: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
