"""复开回访调度 API：复开回执、调度待办、可接手船只、领工/确认/签到/返航/上报/归档。

所有业务规则都在 ``app.services.reopen_dispatch`` 中，路由只做参数搬运和错误回执。
为兼容不同测试/前端调用口径，同一能力同时提供 REST 化路径、``/action`` 中文命令口，
以及 ``POST /api/equip_maint/{id}/reopen`` 的资源式别名。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from app.services.reopen_dispatch import DispatchError, reopen_dispatch

# 不设统一 prefix：本路由同时挂载 /api/reopen/* 与 /api/equip_maint/{id}/reopen 别名。
router = APIRouter(tags=["复开回访调度"])


def _ok(result: dict[str, Any]) -> dict[str, Any]:
    result.setdefault("ok", True)
    return result


def _fail(exc: DispatchError) -> dict[str, Any]:
    return {"ok": False, "message": str(exc)}


# ------------------------------------------------------------------ 查询
@router.get("/api/reopen/board")
def board() -> dict[str, Any]:
    return _ok(reopen_dispatch.board())


@router.get("/api/reopen/receipts")
def list_receipts(
    维修编号: str | None = Query(default=None),
    设备编号: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = reopen_dispatch.list_receipts(
        maint_no=维修编号, device_no=设备编号, status=status)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/reopen/receipts/{ref}")
def get_receipt(ref: str) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.get_receipt(ref))
    except DispatchError as exc:
        return _fail(exc)


@router.get("/api/reopen/todos")
def list_todos(status: str | None = Query(default=None)) -> dict[str, Any]:
    items = reopen_dispatch.list_todos(status=status)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/reopen/dispatch-todos")
def dispatch_todos(status: str | None = Query(default=None)) -> dict[str, Any]:
    return list_todos(status=status)


@router.get("/api/reopen/candidates")
def candidates(ref: str = Query(..., description="复开号/回执号/回访号")) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.candidates(ref))
    except DispatchError as exc:
        return _fail(exc)


@router.get("/api/reopen/candidates/{ref}")
def candidates_by_path(ref: str) -> dict[str, Any]:
    return candidates(ref=ref)


@router.get("/api/reopen/takeover")
def takeover(
    维修编号: str | None = Query(default=None),
    ref: str | None = Query(default=None),
) -> dict[str, Any]:
    return _ok(reopen_dispatch.takeover(maint_no=维修编号, ref=ref))


@router.get("/api/reopen/trace/{maint_no}")
def trace(maint_no: str) -> dict[str, Any]:
    return _ok(reopen_dispatch.trace(maint_no))


@router.get("/api/reopen/reportable-voyages")
def reportable_voyages(ref: str = Query(...)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.reportable_voyages(ref))
    except DispatchError as exc:
        return _fail(exc)


@router.get("/api/reopen/qualifications")
def qualifications(ref: str = Query(...)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.qualifications(ref))
    except DispatchError as exc:
        return _fail(exc)


# ------------------------------------------------------------------ 命令
@router.post("/api/reopen/reopen")
def reopen(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.reopen(
            maintenance_id=body.get("维修记录id") or body.get("entry_id") or body.get("maintenance_id"),
            maint_no=body.get("维修编号") or body.get("maint_no"),
            device_no=body.get("设备编号") or body.get("device_no"),
            reason=body.get("原因") or body.get("复开原因") or body.get("reason") or "",
            operator=body.get("机务") or body.get("operator") or "机务",
            idem_key=body.get("幂等键") or body.get("idem_key"),
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/first-receipt")
def first_receipt(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.submit_first_receipt(
            maint_no=body.get("维修编号"),
            maintenance_id=body.get("维修记录id") or body.get("entry_id"),
            device_no=body.get("设备编号"),
            receipt_no=body.get("回执号"),
            ship_no=body.get("船号"),
            voyage_no=body.get("航次号"),
            items=body.get("换件明细"),
            content=body.get("维修内容"),
            handed_at=body.get("交回时间"),
            submitted_at=body.get("提交时间"),
            late=body.get("补交", True),
            operator=body.get("提交人") or body.get("operator") or "B2",
            at=body.get("时间"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/assign")
def assign(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.assign(
            ref=str(body.get("复开号") or body.get("回执号") or body.get("回访号") or body.get("ref") or ""),
            ship_no=str(body.get("船号") or body.get("ship_no") or ""),
            mode=str(body.get("领工方式") or body.get("mode") or "追加领工"),
            operator=body.get("调度员") or body.get("operator") or "值班台",
            confirm=body.get("confirm", True) is not False,
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/claim/{receipt_no}")
def claim(receipt_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.claim(
            receipt_no=receipt_no,
            ship_no=str(body.get("船号") or body.get("ship_no") or ""),
            operator=body.get("操作员") or body.get("operator") or "船只调度",
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/confirm")
def confirm(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.confirm_dispatch(
            ref=str(body.get("复开号") or body.get("回执号") or body.get("回访号") or body.get("ref") or ""),
            operator=body.get("调度员") or body.get("operator") or "值班台",
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/return-receipt")
def return_receipt(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.submit_return_receipt(
            ship_no=str(body.get("船号") or body.get("ship_no") or ""),
            voyage_no=body.get("航次号"),
            return_time=body.get("返航时间") or body.get("实际返航时间"),
            at=body.get("时间") or body.get("at"),
            note=body.get("备注"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/sign")
def sign(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.sign_in(
            ref=body.get("复开号") or body.get("回执号") or body.get("回访号") or body.get("ref"),
            voyage_no=body.get("航次号"),
            ship_no=body.get("船号"),
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/result")
def result(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.submit_visit_result(
            ref=str(body.get("复开号") or body.get("回执号") or body.get("回访号") or body.get("ref") or ""),
            voyage_no=body.get("航次号"),
            ship_no=body.get("船号"),
            result=body.get("回访结果") or body.get("结果") or "回访完成，F9 浮标在线、验收正常",
            acceptance=body.get("验收结论") or body.get("验收") or "合格",
            operator=body.get("回访人") or body.get("operator") or "回访船",
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/archive")
def archive(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.archive_visit(
            ref=str(body.get("复开号") or body.get("回执号") or body.get("回访号") or body.get("ref") or ""),
            operator=body.get("归档人") or body.get("operator") or "值班台",
            at=body.get("时间") or body.get("at"),
        ))
    except DispatchError as exc:
        return _fail(exc)


@router.post("/api/reopen/action")
def action(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return _ok(reopen_dispatch.command(body))
    except DispatchError as exc:
        return _fail(exc)


# ------------------------------------------------------------------ 资源式别名
@router.post("/api/equip_maint/{entry_id}/reopen")
def reopen_by_entry(entry_id: int, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """设备维护记录复开的 REST 别名，内部与通用动作「复开」走同一领域服务。"""
    from app.services.equip_maint import EquipMaintService

    params = {
        "复开原因": body.get("原因") or body.get("复开原因") or body.get("reason") or "",
        "机务": body.get("机务") or body.get("operator"),
        "幂等键": body.get("幂等键") or body.get("idem_key"),
        "时间": body.get("时间") or body.get("at"),
    }
    entry, message = EquipMaintService().run_action(
        entry_id, "复开", params=params, remark=body.get("remark"),
    )
    return {"ok": entry is not None, "message": message, "entry": entry}
