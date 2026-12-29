"""启动前核对当前解释器和后端依赖，不启动服务或打开业务数据库。"""

import importlib
import importlib.metadata
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"


def check() -> int:
    print("Python " + sys.version.split()[0] + " (" + sys.executable + ")")
    if sys.version_info < (3, 11):  # noqa: UP036 - 自检先于项目环境执行
        print("请激活 Python 3.12 或更高版本的环境。")
        return 1
    import tomllib

    if sys.version_info < (3, 12):  # noqa: UP036 - 兼容已有安装
        print("提示：当前为 3.11 兼容环境，新安装请使用 Python 3.12+。")
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf8"))["project"]
    missing = []
    # 依赖清单来自项目本身。可选的 Windows 清理组件不阻止正常对战。
    for spec in project["dependencies"]:
        name = re.split(r"[\[<>=!~; ]", spec)[0]
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
            continue
        minimum = re.search(r">=([\d.]+)", spec)
        if minimum and version(installed) < version(minimum[1]):
            print(f"提示：{name} {installed} 低于推荐的 {minimum[1]}，建议更新。")
    if missing:
        print("缺少后端依赖：" + "、".join(missing))
        return 1
    sys.path.insert(0, str(BACKEND))
    if sys.platform == "win32":
        try:
            importlib.import_module("send2trash.win.modern")
        except ImportError:
            print("提示：缺少 Windows 回收站组件，旧资料可预览，暂不能清理。")
    try:
        for module in ("uvicorn", "app.main"):
            importlib.import_module(module)
    except ImportError as exc:
        print(f"无法加载 {exc.name or module}，请核对后端依赖和 Python 环境。")
        return 1
    except Exception as exc:
        print(f"无法加载后端（{type(exc).__name__}），请检查 backend/.env 和项目版本。")
        return 1
    return 0


def version(value: str) -> tuple:
    return tuple(map(int, re.findall(r"\d+", value)))


if __name__ == "__main__":
    sys.exit(check())
