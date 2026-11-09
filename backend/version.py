"""慧眸认知 - 版本信息（唯一来源）。

所有需要版本号的地方（config.version、frontend/package.json、README、
pyproject 动态版本）都从这里取值，避免多处硬编码漂移。
"""

APP_NAME = "慧眸认知"
APP_NAME_EN = "huimou-cognition"

__version__ = "1.17.0"


def short_version() -> str:
    """返回 vX.Y.Z 格式的展示版本。"""
    return "v" + __version__
