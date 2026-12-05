"""设备维护领域服务：字段、状态和动作来自业务配置，复开回访链路委托给领域编排服务。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class EquipMaintService(BaseModuleService):
    MODULE = "equip_maint"
    ENTITY = "养殖设备"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    # 维修编号/设备编号是复开串联的业务主键，纳入通用字段以便登记与检索。
    LIST_FIELDS = [
        "维修编号", "设备编号", "设备名称", "安装位置", "型号",
        "上次维护", "下次维护", "维护人员", "状态",
    ]
    REQUIRED_FIELDS = ["设备名称", "安装位置", "型号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "复开", "已撤回"]
    ACTION_RULES = {
        "提交确认": "待确认",
        "提交养殖设备": "已确认",
        "撤回记录": "已撤回",
        # 复开动作不走基类的简单状态替换，由 ReopenDispatchService 编排回执与回访待办。
        "复开": "复开",
        "复开维修": "复开",
        "申请复开": "复开",
        "复开调度": "复开",
        "重新复开": "复开",
        "复开设备": "复开",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 这些动作携带调度参数（复开原因、幂等键等），需要跨模块事务编排。
    REOPEN_ACTIONS = {
        "复开", "复开维修", "申请复开", "复开调度", "重新复开", "复开设备",
    }

    def run_action(
        self,
        entry_id: int,
        action: str,
        params: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action in self.REOPEN_ACTIONS:
            from app.services.reopen_dispatch import DispatchError, reopen_dispatch

            try:
                result = reopen_dispatch.reopen(
                    maintenance_id=entry_id,
                    reason=(params or {}).get("原因")
                    or (params or {}).get("复开原因")
                    or (params or {}).get("reason")
                    or remark
                    or "",
                    operator=(params or {}).get("机务") or (params or {}).get("operator") or "机务",
                    idem_key=(params or {}).get("幂等键") or (params or {}).get("idem_key"),
                    at=(params or {}).get("时间") or (params or {}).get("at"),
                )
            except DispatchError as exc:
                return None, str(exc)
            maintenance = result.get("maintenance") or {}
            maintenance["最新复开号"] = result["receipt"]["复开号"]
            maintenance["复开调度回执"] = {
                "回执号": result["receipt"]["回执号"],
                "复开号": result["receipt"]["复开号"],
                "回访号": result["visit"]["回访号"],
                "待办状态": result["visit"]["状态"],
                "幂等返回": bool(result.get("idempotent")),
            }
            prefix = "同一掉线事件已复开，未重复派单" if result.get("idempotent") else "设备已复开并生成复开调度回执"
            return maintenance, f"{prefix}：{result['receipt']['复开号']}"
        return super().run_action(entry_id, action)
