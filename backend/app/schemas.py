"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    # 带参动作（复开原因、指派船只、航次号、回执时间等）统一从 params/values 传入；
    # 顶层额外字段也会被合并进参数，兼容直接 {"action": ..., "船号": "B2"} 的调用。
    params: dict[str, Any] = Field(default_factory=dict)
    values: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    def merged_params(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for source in (self.params, self.values, self.options):
            if isinstance(source, dict):
                merged.update({k: v for k, v in source.items() if v is not None})
        for key, value in (self.model_extra or {}).items():
            if key in {"action", "remark", "params", "values", "options"}:
                continue
            if value is not None:
                merged.setdefault(key, value)
        if self.remark and "备注" not in merged:
            merged.setdefault("备注", self.remark)
        return merged
