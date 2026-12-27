"""Validated metric definition. The worker never imports a user-selected module."""

from __future__ import annotations

import ast
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_MODULES = {"math": {"math"}, "pandas": {"pd", "pandas"}, "numpy": {"np", "numpy"}}
_FUNCTIONS = {"abs", "len", "round", "int", "float", "min", "max", "sum", "range"}
_ATTRIBUTES = set(
    [
        "DataFrame",
        "Series",
        "empty",
        "columns",
        "shape",
        "size",
        "iloc",
        "loc",
        "get",
        "copy",
        "sum",
        "mean",
        "median",
        "std",
        "var",
        "min",
        "max",
        "abs",
        "round",
        "quantile",
        "count",
        "nunique",
        "unique",
        "groupby",
        "reset_index",
        "rename",
        "dropna",
        "fillna",
        "isna",
        "notna",
        "sort_values",
        "drop_duplicates",
        "rank",
        "cumsum",
        "diff",
        "shift",
        "pct_change",
        "clip",
        "where",
        "isin",
        "between",
        "to_numpy",
        "array",
        "asarray",
        "average",
        "nanmean",
        "nansum",
        "nanmedian",
        "percentile",
        "sqrt",
        "log",
        "log10",
        "exp",
        "floor",
        "ceil",
        "isnan",
        "isfinite",
        "pi",
        "e",
        "nan",
        "corr",
        "cov",
        "prod",
        "idxmin",
        "idxmax",
    ]
)
_NODES = (
    ast.Module,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Return,
    ast.Assign,
    ast.AugAssign,
    ast.If,
    ast.IfExp,
    ast.For,
    ast.While,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Expr,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Subscript,
    ast.Slice,
    ast.Attribute,
    ast.Call,
    ast.keyword,
    ast.Compare,
    ast.cmpop,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.USub,
    ast.UAdd,
    ast.And,
    ast.Or,
    ast.Not,
    ast.BitAnd,
    ast.BitOr,
    ast.Invert,
    ast.Import,
    ast.alias,
)


def checked_source(code: str, scope: str) -> str:
    """Accept one entry point. Erase imports and annotations before isolated execution."""
    try:
        tree = ast.parse(code)
        nodes = list(ast.walk(tree))
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ValueError("Python 代码语法错误") from exc
    defs = [n for n in nodes if isinstance(n, ast.FunctionDef)]
    name, args = (
        ("compute", ["df", "params"])
        if scope == "group"
        else ("compute_table", ["df", "group_cols", "params"])
    )
    if (
        len(nodes) > 1500
        or len(defs) != 1
        or defs[0] not in tree.body
        or any(not isinstance(n, (ast.FunctionDef, ast.Import)) for n in tree.body)
    ):
        raise ValueError("只允许一个计算函数及受支持的导入")
    fn = defs[0]
    a = fn.args
    if (
        fn.name != name
        or [x.arg for x in a.args] != args
        or a.defaults
        or a.kwonlyargs
        or a.posonlyargs
        or a.vararg
        or a.kwarg
        or fn.decorator_list
        or getattr(fn, "type_params", [])
    ):
        raise ValueError(f"请定义 {name}({', '.join(args)})")
    # Annotations are documentation only. Never evaluate them.
    if fn.returns and ast.unparse(fn.returns) not in {
        "float | int | None",
        "float",
        "int",
        "pd.DataFrame",
        "pandas.DataFrame",
    }:
        raise ValueError("不支持的返回类型")
    fn.returns = None
    for arg in a.args:
        if arg.annotation:
            raise ValueError("请移除参数类型标注")
    names = set(args) | _FUNCTIONS | {"math", "np", "pd", "pandas", "numpy"}
    names.update(n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    blocked = {
        "os",
        "sys",
        "subprocess",
        "socket",
        "pathlib",
        "open",
        "eval",
        "exec",
        "compile",
        "getattr",
        "setattr",
        "globals",
        "locals",
        "vars",
        "type",
        "builtins",
        "input",
        "print",
    }
    for n in ast.walk(tree):
        if not isinstance(n, _NODES):
            raise ValueError(f"禁止的 Python 语法 {type(n).__name__}")
        if isinstance(n, ast.alias) and (n.asname or n.name) not in _MODULES.get(n.name, set()):
            raise ValueError("仅允许 math、numpy (np)、pandas (pd)")
        if isinstance(n, ast.Name) and (
            n.id not in names or n.id in blocked or n.id.startswith("_")
        ):
            raise ValueError("禁止的 Python 名称")
        if isinstance(n, ast.Attribute) and (
            n.attr not in _ATTRIBUTES or isinstance(n.ctx, ast.Store)
        ):
            raise ValueError("禁止的属性或方法")
        if isinstance(n, ast.keyword) and (not n.arg or n.arg.startswith("_")):
            raise ValueError("禁止的关键字参数")
        if isinstance(n, ast.Call) and not (
            isinstance(n.func, ast.Attribute)
            or isinstance(n.func, ast.Name)
            and n.func.id in _FUNCTIONS
        ):
            raise ValueError("禁止动态函数调用")
    for node in ast.walk(tree):
        for field, body in ast.iter_fields(node):
            if field in {"body", "orelse"} and isinstance(body, list):
                for i, item in enumerate(body):
                    if isinstance(item, ast.Import):
                        body[i] = ast.Pass()
    try:
        return ast.unparse(tree)
    except RecursionError as exc:
        raise ValueError("计算表达式过深") from exc


class PythonConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    python_source_type: Literal["custom", "template"] = "custom"
    python_template_id: str | None = None
    code: str = Field(min_length=1, max_length=12000)
    dependencies: list[str] = Field(min_length=1, max_length=64)
    pre_aggregate: dict[str, Literal["sum", "avg", "min", "max", "count"]] = Field(
        default_factory=dict
    )
    pre_filter: str | None = Field(None, max_length=2000)
    scope: Literal["group", "table"] = "group"
    max_input_rows: int = Field(50000, ge=1, le=99999)

    @model_validator(mode="after")
    def validate_config(self) -> PythonConfig:
        if self.python_source_type != "custom" or self.python_template_id is not None:
            raise ValueError("尚未注册 Python 函数模板")
        if len(set(self.dependencies)) != len(self.dependencies) or any(
            not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", d) for d in self.dependencies
        ):
            raise ValueError("依赖物理列无效或重复")
        if self.pre_aggregate.keys() - set(self.dependencies):
            raise ValueError("预聚合只能引用依赖列")
        checked_source(self.code, self.scope)
        return self
