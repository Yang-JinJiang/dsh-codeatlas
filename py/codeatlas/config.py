"""仓库级配置。

放在仓库根的 codeatlas.json，不写代码就能告诉引擎：
网关前缀、路径别名、要忽略的目录。企业项目几乎都有这些约定，
硬编码在解析器里会在第二个项目上失效。
"""

from __future__ import annotations

import json
import os


def load_config(root: str) -> dict:
    path = os.path.join(root, "codeatlas.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {"_error": f"codeatlas.json 无法解析：{path}"}
    if not isinstance(data, dict):
        return {"_error": "codeatlas.json 必须是对象"}
    return data
