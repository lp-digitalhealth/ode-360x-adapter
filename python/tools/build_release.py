"""Make the files of a release that do not depend on the computer: `python python/tools/build_release.py --out dist`.

The Python package and the settings example. The container images are made by the build, one on each kind of processor
(.github/workflows/ci.yml). The version is `__version__` in ode_adapter/__init__.py, and nowhere else."""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.M)


def version() -> str:
    return VERSION.search((REPO / "python" / "ode_adapter" / "__init__.py").read_text(encoding="utf-8"))[1]


def build_package(out: Path, other_version: str | None = None) -> Path:
    """The package, from a copy that also holds the licence. `other_version` is for tests of an update."""
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        copy = Path(temporary) / "python"
        shutil.copytree(REPO / "python" / "ode_adapter", copy / "ode_adapter", ignore=shutil.ignore_patterns("__pycache__"))
        for file in (REPO / "python" / "pyproject.toml", REPO / "python" / "README.md", REPO / "LICENSE"):
            shutil.copy(file, copy)
        if other_version:
            init = copy / "ode_adapter" / "__init__.py"
            init.write_text(VERSION.sub(f'__version__ = "{other_version}"', init.read_text(encoding="utf-8")), encoding="utf-8")
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", "--wheel-dir", str(out.resolve()), str(copy)], check=True)
    return out / f"ode_360x_adapter-{other_version or version()}-py3-none-any.whl"


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__)
    ask.add_argument("--out", type=Path, required=True)
    out = ask.parse_args().out
    package = build_package(out)
    if not package.is_file():
        sys.exit(f"FAILED: {package} was not made")
    shutil.copy(REPO / "docs" / "bridge.env.example", out)
    print(*sorted(file.name for file in out.iterdir()), sep="\n")


if __name__ == "__main__":
    main()
