"""请求路径常量。

企业前端很少把 URL 直接写在调用点上，通常是：

    const PREFIX = '/prod-api'
    export const ORDER = `${PREFIX}/order`

    request({ url: ORDER + '/detail' })

这种写法用字面量正则一个也抓不到。这里做一层很窄的常量折叠：
只看同一个文件里的 `const NAME = '<字面量>'` 和 `const NAME = `模板``，
把它们代回调用点。不做表达式求值，也不跨文件——跨文件会引入不确定，
而错误的路径比缺失的路径更糟。
"""

from __future__ import annotations

import re

_CONST_RE = re.compile(
    r"""(?:^|[\s;{])(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*[`'"]([^`'"]*)[`'"]"""
)
_TEMPLATE_REF = re.compile(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}")
# const NAME = 表达式（不是引号开头），可能是常量拼接
_CONST_EXPR_RE = re.compile(
    r"""(?:^|[\s;{])(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([^\n;]+)"""
)


def collect_constants(text: str) -> dict[str, str]:
    """收集文件内能确定值的常量，包括"由别的常量拼出来的"。

    先收字面量，再收表达式。表达式只在能完全折叠成以 / 开头的路径时才收，
    否则丢掉——留一个半成品比不留更容易误导。
    """
    out: dict[str, str] = {}
    for m in _CONST_RE.finditer(text):
        name, value = m.group(1), m.group(2)
        for ref in _TEMPLATE_REF.finditer(value):
            inner = out.get(ref.group(1))
            if inner is not None:
                value = value.replace(ref.group(0), inner)
        out[name] = value

    for _ in range(2):  # 两轮足够处理 A -> B -> C 这种浅依赖
        for m in _CONST_EXPR_RE.finditer(text):
            name, expr = m.group(1), m.group(2).strip()
            if name in out or expr.startswith(("'", '"', "`")):
                continue
            folded = resolve_path_expr(expr, out)
            if folded:
                out[name] = folded
    return out


def resolve_path_expr(expr: str, consts: dict[str, str]) -> str | None:
    """把 `ORDER + '/detail'`、`${PREFIX}/x` 这类表达式折叠成一个路径。

    折叠不出以 / 开头的结果就返回 None：不猜。
    """
    if not expr:
        return None
    result = expr.strip().strip("`'\"")

    for name, value in consts.items():
        # 模板插值
        result = result.replace("${" + name + "}", value)
        # 字符串拼接：先替换掉出现在拼接里的标识符
        result = re.sub(r"(?<![\w.$])" + re.escape(name) + r"(?![\w$])", value, result)

    # 去掉残留的引号和加号
    result = result.replace("+", "").replace("'", "").replace('"', "").replace("`", "")
    result = re.sub(r"\s+", "", result) or ""
    if not result.startswith("/"):
        return None
    # 还有没展开的插值，说明折叠不可靠
    if "${" in result:
        return None
    return result


def url_exprs(text: str) -> list[tuple[int, str]]:
    """抽出所有可能是 URL 的表达式及其偏移。"""
    out: list[tuple[int, str]] = []
    patterns = (
        re.compile(r"""\burl\s*:\s*([^,}\n]+)"""),
        re.compile(r"""(?:fetch|axios\.\w+|request\.\w+)\s*\(\s*([^,)\n]+)"""),
    )
    for rx in patterns:
        for m in rx.finditer(text):
            out.append((m.start(1), m.group(1)))
    return out
