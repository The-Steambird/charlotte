import tomllib

from utils.paths import bundle_root


def read_version() -> str:
    path = bundle_root() / "pyproject.toml"
    pyproject = tomllib.loads(path.read_text("utf-8"))
    return pyproject["project"]["version"]


__version__ = read_version()
