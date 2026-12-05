"""船只调度领域服务：字段、状态和动作来自业务配置，回访领工/签到/返航委托复开编排服务。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ShipScheduleService(BaseModuleService):
    MODULE = "ship_schedule"
    ENTITY = "作业船只"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "航次号", "船名", "船号", "船舶编号", "作业类型", "船长",
        "出航时间", "计划返航时间", "返航时间", "实际返航时间",
        "当前位置", "在航状态", "回访资格", "资质齐全", "领工状态", "燃料消耗",
    ]
    REQUIRED_FIELDS = ["船名", "船号", "作业类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交作业船只": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 复开回访链路相关动作（动作名与值班台/船只调度的操作口径一致）。
    DISPATCH_ACTIONS = {
        "领取回访", "认领回访", "按回执领取", "认领",
        "追加领工", "追加派工", "追加派船", "独立领工", "独立派工",
        "调度确认", "确认调度", "确认领工",
        "签到", "签到打卡", "到岗签到", "打卡签到",
        "提交真实返航回执", "返航回执", "登记真实返航", "提交返航回执",
        "提交回访结果", "上报回访结果", "回访上报", "提交回访验收", "回访结果上报",
        "归档回访", "回访归档", "确认归档", "归档",
    }

    def run_action(
        self,
        entry_id: int,
        action: str,
        params: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action not in self.DISPATCH_ACTIONS:
            return super().run_action(entry_id, action)

        from app.services.reopen_dispatch import DispatchError, reopen_dispatch

        params = params or {}
        ship_row = store.find(self.MODULE, entry_id)
        if ship_row is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ship_no = str(
            ship_row.get("船号") or ship_row.get("船舶编号") or ship_row.get("船名") or ""
        ).strip()
        ref = (
            params.get("复开号")
            or params.get("回执号")
            or params.get("复开调度回执号")
            or params.get("回访号")
            or params.get("ref")
            or remark
            or ""
        ).strip()

        try:
            if action in ("领取回访", "认领回访", "按回执领取", "认领"):
                result = reopen_dispatch.claim(
                    receipt_no=ref or params.get("receipt_no") or "",
                    ship_no=params.get("船号") or ship_no,
                    operator=params.get("操作员") or params.get("调度员") or "船只调度",
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            elif action in ("追加领工", "追加派工", "追加派船"):
                result = reopen_dispatch.assign(
                    ref=ref, ship_no=params.get("船号") or ship_no,
                    mode="追加领工", operator=params.get("调度员") or "值班台",
                    confirm=params.get("confirm", True) is not False,
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            elif action in ("独立领工", "独立派工"):
                result = reopen_dispatch.assign(
                    ref=ref, ship_no=params.get("船号") or ship_no,
                    mode="独立领工", operator=params.get("调度员") or "值班台",
                    confirm=params.get("confirm", True) is not False,
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            elif action in ("调度确认", "确认调度", "确认领工"):
                result = reopen_dispatch.confirm_dispatch(
                    ref=ref or self._active_ref_for_ship(ship_no),
                    operator=params.get("调度员") or "值班台",
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            elif action in ("签到", "签到打卡", "到岗签到", "打卡签到"):
                result = reopen_dispatch.sign_in(
                    ref=ref, voyage_no=params.get("航次号"),
                    ship_no=params.get("船号") or ship_no,
                    at=params.get("时间") or params.get("at"),
                )
                entry = result.get("voyage") or result["visit"]
                message = result["message"]
            elif action in ("提交真实返航回执", "返航回执", "登记真实返航", "提交返航回执"):
                result = reopen_dispatch.submit_return_receipt(
                    ship_no=params.get("船号") or ship_no,
                    voyage_no=params.get("航次号"),
                    return_time=params.get("返航时间") or params.get("实际返航时间"),
                    at=params.get("时间") or params.get("at"),
                    note=params.get("备注") or remark,
                )
                entry = store.find(self.MODULE, entry_id) or result["ship"]
                message = result["message"]
            elif action in ("提交回访结果", "上报回访结果", "回访上报", "提交回访验收", "回访结果上报"):
                result = reopen_dispatch.submit_visit_result(
                    ref=ref, voyage_no=params.get("航次号"),
                    ship_no=params.get("船号") or ship_no,
                    result=params.get("回访结果") or params.get("结果") or remark or "回访正常，F9浮标在线",
                    acceptance=params.get("验收结论") or params.get("验收") or "合格",
                    operator=params.get("回访人") or params.get("操作员") or ship_row.get("船长"),
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            elif action in ("归档回访", "回访归档", "确认归档", "归档"):
                result = reopen_dispatch.archive_visit(
                    ref=ref or self._active_ref_for_ship(ship_no),
                    operator=params.get("归档人") or "值班台",
                    at=params.get("时间") or params.get("at"),
                )
                entry = result["visit"]
                message = result["message"]
            else:  # pragma: no cover - 集合已覆盖
                return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        except DispatchError as exc:
            return None, str(exc)
        return entry, message

    @staticmethod
    def _active_ref_for_ship(ship_no: str) -> str:
        """未显式给复开号时，找到该船当前未归档的回访对应的原复开号。"""
        from app.services.reopen_dispatch import reopen_dispatch

        doc = reopen_dispatch._doc()  # noqa: SLF001
        for visit in reversed(doc.get("visits", [])):
            if visit.get("指派船号") == ship_no and visit.get("状态") != "已归档":
                return str(visit.get("复开号") or visit.get("回执号") or "")
        return ""
