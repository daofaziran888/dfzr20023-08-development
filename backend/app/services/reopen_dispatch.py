"""复开回访链路领域编排。

业务主线（浮标 F9 场景）：

1. 设备维修（同一维修编号）午前换件交回后，下午验收再次掉线；机务对原维修记录
   执行「复开」，生成一张**复开调度回执**（含原复开号），并向船只调度同步一份
   **待办理回访**（调度待办）。
2. 复开按「同一维修编号只有一份进行中的回访」幂等：重复点击 / 中断重试只返回
   同一张回执、同一条待办，不会再派一趟、不会向同一船只重复发单。
3. 值班台可把回访给原派修船 B2「追加领工」（旧航次仍在 F9 旁），或给资格齐全、
   尚未领工的 B3「独立领工」；船只调度也可按复开调度回执「领取回访」。
4. 调度确认时，旧航次与新回访只保留**一份可签到资格**：追加领工到 B2 时，旧航次
   的签到资格并入复开回访新航次，新航次是唯一能从原复开号上报结果的航次。
5. B2 的真实返航回执稍后抵达时，只写实际返航时间并关闭旧航次签到资格，**不清空**
   已登记的计划/返航时间；船已离开后不能再从旧航次签到。
6. 午前首次维修回执可以补交，但它只登记首次换件事实、挂在同一维修编号下，
   **不能把复开记录直接结案**；回访只有提交结果做完后才能归档。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from app.store import store

FLOW_MODULE = "reopen_flow"
EQUIP_MODULE = "equip_maint"
SHIP_MODULE = "ship_schedule"

COLLECTIONS = ["receipts", "visits", "voyages", "first_receipts", "events"]

# 回访任务状态机。
VISIT_TODO = "待调度"
VISIT_PENDING_CONFIRM = "待调度确认"
VISIT_READY = "待回访"
VISIT_IN_PROGRESS = "回访中"
VISIT_DONE = "已完成待归档"
VISIT_ARCHIVED = "已归档"
ACTIVE_VISIT_STATUSES = {
    VISIT_TODO, VISIT_PENDING_CONFIRM, VISIT_READY, VISIT_IN_PROGRESS, VISIT_DONE,
}


class DispatchError(ValueError):
    """业务规则不满足；路由层统一转成 ``ok=False`` 的业务回执。"""


def _now(at: str | None = None) -> str:
    if at:
        return str(at)
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _date_compact(at: str | None = None) -> str:
    text = _now(at)
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    return digits or datetime.now().strftime("%Y%m%d")


def _truthy(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"true", "1", "yes", "y", "是", "齐全", "合格", "有"}


class ReopenDispatchService:
    """复开调度回执 → 回访待办 → 领工/确认 → 签到/返航/上报 → 归档。"""

    # ------------------------------------------------------------------ 存储
    @staticmethod
    def _empty_doc() -> dict[str, Any]:
        return {key: [] for key in COLLECTIONS} | {"seq": {"event": 0}}

    def _doc(self) -> dict[str, Any]:
        rows = store.rows(FLOW_MODULE)
        if not rows:
            return self._empty_doc()
        doc = rows[0]
        for key in COLLECTIONS:
            doc.setdefault(key, [])
        doc.setdefault("seq", {"event": 0})
        return doc

    @staticmethod
    def _flow_doc(tx: Any) -> dict[str, Any]:
        rows = tx.data[FLOW_MODULE]
        if rows:
            doc = rows[0]
        else:
            doc = ReopenDispatchService._empty_doc()
            rows.append(doc)
        for key in COLLECTIONS:
            doc.setdefault(key, [])
        doc.setdefault("seq", {"event": 0})
        return doc

    def _event(
        self,
        doc: dict[str, Any],
        *,
        maint_no: str,
        kind: str,
        title: str,
        detail: str = "",
        ref: str = "",
        at: str | None = None,
    ) -> dict[str, Any]:
        doc["seq"]["event"] = int(doc["seq"].get("event", 0)) + 1
        event = {
            "id": doc["seq"]["event"],
            "时间": _now(at),
            "维修编号": maint_no or "",
            "类型": kind,
            "标题": title,
            "明细": detail,
            "关联单号": ref or "",
        }
        doc["events"].append(event)
        return event

    # ------------------------------------------------------------ 查找/解析
    @staticmethod
    def _find_ship(ships: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        if ref is None or str(ref).strip() == "":
            return None
        s = str(ref).strip()
        exact_keys = ("船号", "船舶编号", "船名")
        for row in ships:
            if any(str(row.get(key) or "") == s for key in exact_keys):
                return row
            if str(row.get("id") or "") == s:
                return row
        for row in ships:
            haystack = f"{row.get('船号', '')}{row.get('船舶编号', '')}{row.get('船名', '')}"
            if s in haystack:
                return row
        return None

    @staticmethod
    def _resolve_maintenance(
        maints: list[dict[str, Any]],
        *,
        maintenance_id: Any = None,
        maint_no: str | None = None,
        device_no: str | None = None,
    ) -> dict[str, Any] | None:
        if maintenance_id is not None:
            try:
                mid = int(maintenance_id)
            except (TypeError, ValueError):
                mid = None
            if mid is not None:
                row = next((r for r in maints if int(r.get("id", -1)) == mid), None)
                if row is not None:
                    return row
        for key, value in (("维修编号", maint_no), ("设备编号", device_no)):
            if value:
                row = next((r for r in maints if str(r.get(key) or "").strip() == str(value).strip()), None)
                if row is not None:
                    return row
        if device_no:
            token = str(device_no).strip()
            row = next(
                (r for r in maints
                 if token in str(r.get("设备名称", "")) or token in str(r.get("安装位置", ""))),
                None,
            )
            if row is not None:
                return row
        if maint_no:
            token = str(maint_no).strip()
            return next((r for r in maints if token in str(r.get("维修编号", ""))), None)
        return None

    @staticmethod
    def _maint_no_of(maint: dict[str, Any]) -> str:
        return str(maint.get("维修编号") or f"WX-EQ-{maint.get('id')}")

    @staticmethod
    def _device_of(maint: dict[str, Any]) -> str:
        device = str(maint.get("设备编号") or "").strip()
        if device:
            return device
        name = str(maint.get("设备名称") or "")
        for token in ("F9", "F8", "F10"):
            if token in name:
                return token
        return f"EQ{maint.get('id')}"

    def _resolve_ref(
        self, doc: dict[str, Any], ref: Any
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """按复开号/回执号/回访号定位回执与回访任务。"""
        if ref is None or str(ref).strip() == "":
            return None, None
        s = str(ref).strip()
        receipt = next(
            (r for r in doc["receipts"]
             if s in {str(r.get("回执号") or ""), str(r.get("复开号") or ""), str(r.get("单号") or "")}),
            None,
        )
        visit = next(
            (v for v in doc["visits"]
             if s in {str(v.get("回访号") or ""), str(v.get("复开号") or ""),
                       str(v.get("回执号") or ""), str(v.get("单号") or "")}),
            None,
        )
        if visit is None and receipt is not None:
            visit = next((v for v in doc["visits"] if v.get("回访号") == receipt.get("回访号")), None)
        if receipt is None and visit is not None:
            receipt = next(
                (r for r in doc["receipts"] if r.get("回执号") == visit.get("回执号")), None
            )
        return receipt, visit

    @staticmethod
    def _active_visit_for_maint(doc: dict[str, Any], maint_no: str) -> dict[str, Any] | None:
        return next(
            (v for v in doc["visits"]
             if v.get("维修编号") == maint_no and v.get("状态") != VISIT_ARCHIVED),
            None,
        )

    @staticmethod
    def _receipt_for_visit(doc: dict[str, Any], visit: dict[str, Any]) -> dict[str, Any] | None:
        return next(
            (r for r in doc["receipts"] if r.get("回执号") == visit.get("回执号")), None
        )

    @staticmethod
    def _voyage_returned(voyage: dict[str, Any]) -> bool:
        return bool(voyage.get("实际返航时间")) or voyage.get("状态") == "已返航"

    # ------------------------------------------------------------ 视图序列化
    @staticmethod
    def _visit_view(visit: dict[str, Any]) -> dict[str, Any]:
        view = dict(visit)
        view.setdefault(
            "认领入口",
            {
                "方式": "POST",
                "路径": f"/api/reopen/claim/{visit.get('回执号', '')}",
                "动作": "领取回访",
                "说明": "船只调度按复开调度回执号领取回访，需携带船号",
            },
        )
        return view

    @staticmethod
    def _voyage_view(voyage: dict[str, Any]) -> dict[str, Any]:
        return dict(voyage)

    def _candidate_ships(
        self,
        ships: list[dict[str, Any]],
        maint: dict[str, Any] | None,
        doc: dict[str, Any],
        visit: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        original = str((maint or {}).get("原派修船") or "").strip()
        maint_no = self._maint_no_of(maint) if maint else ""
        candidates: list[dict[str, Any]] = []
        for ship in ships:
            if ship.get("status") in ("草稿", "已撤回"):
                continue
            ship_no = str(ship.get("船号") or ship.get("船舶编号") or "").strip()
            if not ship_no:
                continue
            qual_flag = ship.get("回访资格")
            qual_ok = _truthy(ship.get("资质齐全"), True) and _truthy(qual_flag, True)
            explicit_revisit = qual_flag is not None and _truthy(qual_flag, False)
            type_text = str(ship.get("作业类型") or "")
            is_original = bool(original) and ship_no == original
            is_repair_type = any(token in type_text for token in ("维修", "回访", "检修", "巡检"))
            # 只把与本次 F9 回访相关、具备回访资质或原派关系的船列为可接手人，
            # 避免把无关的投喂/收获船只混入候选。
            if not (explicit_revisit or is_original or is_repair_type):
                continue
            actual_return = ship.get("实际返航时间") or ""
            returned = bool(actual_return) or "已返航" in str(ship.get("在航状态") or "")
            voyages = [
                self._voyage_view(v) for v in doc["voyages"]
                if v.get("船号") == ship_no and (not maint_no or v.get("维修编号") == maint_no)
            ]
            open_old = next(
                (v for v in voyages if "旧航次" in str(v.get("角色") or "") and not self._voyage_returned(v)),
                None,
            )
            already_assigned = bool(visit and visit.get("指派船号") == ship_no)
            can_take = qual_ok and not returned
            if is_original and open_old is not None:
                relation = f"原派修船，旧航次 {open_old['航次号']} 仍停在作业点 F9 旁"
                suggest = "追加领工"
            elif is_original:
                relation = "原派修船" + ("，已真实返航" if returned else "，在作业点附近")
                suggest = "追加领工" if can_take else "暂不可接手"
            elif returned:
                relation = "资质齐全但已真实返航"
                suggest = "暂不可接手"
            else:
                relation = str(ship.get("领工状态") or "资质齐全、尚未领工")
                suggest = "独立领工"
            candidates.append({
                "船号": ship_no,
                "船名": ship.get("船名"),
                "船长": ship.get("船长"),
                "资质齐全": _truthy(ship.get("资质齐全"), True),
                "回访资格": _truthy(qual_flag, True),
                "资质说明": ship.get("资质说明") or "",
                "当前位置": ship.get("当前位置") or "",
                "在航状态": ship.get("在航状态") or "",
                "计划返航时间": ship.get("计划返航时间") or ship.get("返航时间") or "",
                "实际返航时间": actual_return or None,
                "是否已真实返航": returned,
                "资格是否满足": qual_ok,
                "可到场接手": can_take,
                "与本次回访关系": relation,
                "建议领工方式": suggest,
                "已有相关航次": voyages,
                "本次是否已指派": already_assigned,
                # 兼容英文键，方便不同测试口径读取。
                "ship_no": ship_no,
                "qualified": qual_ok,
                "available": can_take,
                "suggested_mode": suggest,
            })
        # 原派船排在最前（若仍可接手），其余按船号稳定排序。
        candidates.sort(key=lambda c: (not (c["船号"] == original and c["可到场接手"]), c["船号"]))
        return candidates

    def _receipt_view(
        self,
        doc: dict[str, Any],
        receipt: dict[str, Any],
        ships: list[dict[str, Any]] | None = None,
        maint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        view = dict(receipt)
        visit = next((v for v in doc["visits"] if v.get("回执号") == receipt.get("回执号")), None)
        view["回访任务"] = self._visit_view(visit) if visit else None
        if ships is not None:
            view["候选船只"] = self._candidate_ships(ships, maint, doc, visit)
        return view

    # ------------------------------------------------------------ 复开（幂等）
    def reopen(
        self,
        *,
        maintenance_id: Any = None,
        maint_no: str | None = None,
        device_no: str | None = None,
        reason: str = "",
        operator: str = "机务",
        idem_key: str | None = None,
        at: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE, SHIP_MODULE]) as tx:
            maints = tx.data[EQUIP_MODULE]
            ships = tx.data[SHIP_MODULE]
            maint = self._resolve_maintenance(
                maints, maintenance_id=maintenance_id, maint_no=maint_no, device_no=device_no,
            )
            if maint is None:
                raise DispatchError(
                    f"未找到维修记录：id={maintenance_id}，维修编号={maint_no}，设备编号={device_no}"
                )
            maint_no = self._maint_no_of(maint)
            device = self._device_of(maint)
            reason = str(
                reason or maint.get("复开原因") or "设备验收再次掉线，需复开维修并安排回访"
            ).strip()
            now = _now(at)
            doc = self._flow_doc(tx)

            # 显式幂等键命中（客户端重试携带同一键）。
            if idem_key:
                hit = next((r for r in doc["receipts"] if r.get("幂等键") == idem_key), None)
                if hit is not None:
                    visit = self._receipt_for_visit(doc, hit) and next(
                        (v for v in doc["visits"] if v.get("回执号") == hit.get("回执号")), None
                    )
                    self._event(doc, maint_no=maint_no, kind="REOPEN_REPLAY",
                                title="按幂等键重试，返回原复开回执",
                                detail=f"幂等键 {idem_key} 已生成 {hit.get('复开号')}，不再派单",
                                ref=hit.get("复开号"), at=at)
                    return {
                        "ok": True, "idempotent": True,
                        "message": "请求重试命中同一复开单，未再派一趟",
                        "receipt": self._receipt_view(doc, hit, ships, maint),
                        "visit": self._visit_view(visit) if visit else None,
                        "maintenance": maint,
                    }

            # 同一维修编号存在未归档的回访 → 同一次掉线的重复点击/中断重试，幂等返回。
            existing_visit = self._active_visit_for_maint(doc, maint_no)
            if existing_visit is not None:
                existing_receipt = self._receipt_for_visit(doc, existing_visit) or {}
                self._event(
                    doc, maint_no=maint_no, kind="REOPEN_REPLAY",
                    title="重复复开请求已幂等合并",
                    detail=(f"维修编号 {maint_no} 已有进行中的复开回执 "
                            f"{existing_visit.get('复开号')} / 回访 {existing_visit.get('回访号')}，"
                            "只保留一份待办理回访，未向船只重复发单"),
                    ref=existing_visit.get("复开号"), at=at,
                )
                return {
                    "ok": True, "idempotent": True,
                    "message": "同一掉线已复开：重复点击只产生一份待办理回访，未重复派单",
                    "receipt": self._receipt_view(doc, existing_receipt, ships, maint),
                    "visit": self._visit_view(existing_visit),
                    "maintenance": maint,
                }

            episode = sum(1 for r in doc["receipts"] if r.get("维修编号") == maint_no) + 1
            date = _date_compact(at)
            receipt_no = f"FK-{device}-{date}-{episode:02d}"
            visit_no = f"HF-{device}-{date}-{episode:02d}"
            idem = idem_key or f"{maint_no}::{reason}"
            first_info = maint.get("首次维修") or {}
            original_ship_no = str(maint.get("原派修船") or first_info.get("作业船号") or "").strip()
            original_ship = self._find_ship(ships, original_ship_no) if original_ship_no else None

            receipt = {
                "id": len(doc["receipts"]) + 1,
                "回执号": receipt_no,
                "复开号": receipt_no,
                "单号": receipt_no,
                "类型": "复开调度回执",
                "维修编号": maint_no,
                "设备编号": device,
                "设备名称": maint.get("设备名称"),
                "安装位置": maint.get("安装位置"),
                "复开原因": reason,
                "复开时间": now,
                "机务": operator,
                "复开轮次": episode,
                "幂等键": idem,
                "状态": VISIT_TODO,
                "回访号": visit_no,
                "首次换件": {
                    "维修时间": first_info.get("维修时间"),
                    "交回时间": first_info.get("交回时间"),
                    "维修内容": first_info.get("维修内容"),
                    "换件明细": first_info.get("换件明细") or [],
                    "作业船号": first_info.get("作业船号") or original_ship_no,
                    "航次号": first_info.get("航次号"),
                },
                "说明": "根据维护记录复开待维修设备形成的调度回执，船只调度凭此领取回访",
            }
            visit = {
                "id": len(doc["visits"]) + 1,
                "回访号": visit_no,
                "复开号": receipt_no,
                "回执号": receipt_no,
                "单号": visit_no,
                "维修编号": maint_no,
                "设备编号": device,
                "设备名称": maint.get("设备名称"),
                "安装位置": maint.get("安装位置"),
                "复开原因": reason,
                "创建时间": now,
                "创建人": operator,
                "状态": VISIT_TODO,
                "确认状态": "待领工",
                "领工方式": None,
                "指派船号": None,
                "指派船名": None,
                "航次号": None,
                "有效签到航次号": None,
                "调度确认说明": None,
                "回访结果": None,
                "验收结论": None,
                "完成时间": None,
                "归档时间": None,
                "归档人": None,
                "幂等键": idem,
                "认领入口": {
                    "方式": "POST",
                    "路径": f"/api/reopen/claim/{receipt_no}",
                    "动作": "领取回访",
                    "参数": {"船号": "可接手船只编号"},
                    "说明": "船只调度按复开调度回执号领取回访",
                },
            }
            doc["receipts"].append(receipt)
            doc["visits"].append(visit)

            # 把原派修船的旧航次物化进链路，供后续资格唯一化与返航对账。
            if original_ship is not None:
                self._ensure_old_voyage(doc, original_ship, maint, at=now)

            # 维修记录流转到「复开」，结果同步调度待办；同一维修编号与历史轮次保留。
            maint["status"] = "复开"
            maint["pending"] = True
            maint["abnormal"] = True
            maint["复开号"] = receipt_no
            maint["复开原因"] = reason
            maint["复开次数"] = episode
            maint["复开状态"] = VISIT_TODO
            maint.setdefault("复开记录", []).append({
                "复开号": receipt_no, "原因": reason, "时间": now,
                "机务": operator, "回执号": receipt_no, "状态": VISIT_TODO,
            })

            self._event(
                doc, maint_no=maint_no, kind="REOPEN",
                title="机务根据维护记录复开设备",
                detail=f"复开原因：{reason}；生成复开调度回执 {receipt_no}",
                ref=receipt_no, at=at,
            )
            self._event(
                doc, maint_no=maint_no, kind="TODO_SYNC",
                title="复开结果同步到船只调度待办",
                detail=f"回访待办 {visit_no} 已进入调度队列，可由可到场船只按回执认领或值班台领工",
                ref=visit_no, at=at,
            )
            return {
                "ok": True, "idempotent": False,
                "message": f"已按维修编号 {maint_no} 复开 {device}，生成复开调度回执 {receipt_no} 与回访待办 {visit_no}",
                "receipt": self._receipt_view(doc, receipt, ships, maint),
                "visit": self._visit_view(visit),
                "maintenance": maint,
            }

    def _ensure_old_voyage(
        self,
        doc: dict[str, Any],
        ship: dict[str, Any],
        maint: dict[str, Any],
        *,
        at: str | None = None,
    ) -> dict[str, Any]:
        ship_no = str(ship.get("船号") or ship.get("船舶编号") or ship.get("船名") or "").strip()
        voyage_no = str(ship.get("航次号") or f"VY-{ship_no}-AM").strip()
        existing = next((v for v in doc["voyages"] if v.get("航次号") == voyage_no), None)
        if existing is not None:
            return existing
        actual = str(ship.get("实际返航时间") or "").strip()
        voyage = {
            "id": len(doc["voyages"]) + 1,
            "航次号": voyage_no,
            "船号": ship_no,
            "船名": ship.get("船名"),
            "角色": "首次维修旧航次",
            "任务类型": ship.get("作业类型") or "首次维修",
            "维修编号": self._maint_no_of(maint),
            "设备编号": self._device_of(maint),
            "复开号": None,
            "回访号": None,
            "领工方式": None,
            "出航时间": ship.get("出航时间") or "",
            "计划返航时间": ship.get("计划返航时间") or ship.get("返航时间") or "",
            "返航时间(登记值)": ship.get("返航时间") or "",
            "实际返航时间": actual or None,
            "当前位置": ship.get("当前位置") or "",
            "状态": "已返航" if actual else "作业中",
            "签到资格": not bool(actual),
            "签到状态": "已真实返航，签到资格关闭" if actual else "未签到（旧航次）",
            "签到时间": None,
            "可从复开号上报": False,
            "结果上报时间": None,
            "创建时间": _now(at),
        }
        doc["voyages"].append(voyage)
        return voyage

    # ------------------------------------------------------------ 领工 / 认领
    def assign(
        self,
        *,
        ref: str,
        ship_no: str,
        mode: str = "追加领工",
        operator: str = "值班台",
        confirm: bool = True,
        at: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE, SHIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            ships = tx.data[SHIP_MODULE]
            maints = tx.data[EQUIP_MODULE]
            receipt, visit = self._resolve_ref(doc, ref)
            if visit is None:
                raise DispatchError(f"未找到复开调度回执或回访待办：{ref}")
            if visit.get("状态") == VISIT_ARCHIVED:
                raise DispatchError(f"回访 {visit.get('回访号')} 已归档，不能再领工")
            ship = self._find_ship(ships, ship_no)
            if ship is None:
                raise DispatchError(f"未找到可调度船只：{ship_no}")
            if not _truthy(ship.get("资质齐全"), True) or not _truthy(ship.get("回访资格"), True):
                raise DispatchError(f"船只 {ship_no} 资质不齐全，不能承接 F9 回访")
            ship_code = str(ship.get("船号") or ship.get("船舶编号") or ship_no).strip()
            if "追加" in mode:
                norm_mode = "追加领工"
            elif "认领" in mode or "领取" in mode:
                norm_mode = "调度认领"
            else:
                norm_mode = "独立领工"
            now = _now(at)

            # 幂等/防重单：同一回访已指派同一船 → 重试只返回原领工结果，不再建航次。
            if visit.get("指派船号"):
                if str(visit["指派船号"]) == ship_code:
                    self._event(
                        doc, maint_no=visit["维修编号"], kind="ASSIGN_REPLAY",
                        title="领工请求重试，返回原指派",
                        detail=f"回访 {visit['回访号']} 已由 {ship_code} {visit.get('领工方式')}，未重复发单",
                        ref=visit["回访号"], at=at,
                    )
                    confirm_info = None
                    if confirm and visit.get("确认状态") != "已确认":
                        confirm_info = self._confirm_locked(doc, visit, ships, maints, at, operator)
                    return {
                        "ok": True, "idempotent": True,
                        "message": f"{ship_code} 已领取该回访（{visit.get('领工方式')}），重复请求未重复派单",
                        "receipt": self._receipt_view(doc, receipt or {}, ships,
                                                       self._resolve_maintenance(maints, maint_no=visit["维修编号"])),
                        "visit": self._visit_view(visit),
                        "assignment": self._assignment_view(visit, doc),
                        "confirmation": confirm_info or self._confirmation_view(doc, visit),
                    }
                raise DispatchError(
                    f"回访 {visit['回访号']} 已指派给 {visit.get('指派船号')}，"
                    f"不得再向 {ship_code} 重复发单；请先走调度确认/改派流程"
                )

            maint = self._resolve_maintenance(maints, maint_no=visit["维修编号"])
            date = _date_compact(at)
            voyage_no = f"VY-{ship_code}-{date}-RV{len(doc['voyages']) + 1:02d}"
            voyage = {
                "id": len(doc["voyages"]) + 1,
                "航次号": voyage_no,
                "船号": ship_code,
                "船名": ship.get("船名"),
                "角色": f"复开回访新航次（{norm_mode}）",
                "任务类型": "浮标F9复开回访",
                "维修编号": visit["维修编号"],
                "设备编号": visit.get("设备编号"),
                "复开号": visit["复开号"],
                "回访号": visit["回访号"],
                "领工方式": norm_mode,
                "出航时间": now,
                "计划返航时间": None,
                "实际返航时间": None,
                "当前位置": ship.get("当前位置") or "",
                "状态": "待作业",
                "签到资格": True,
                "签到状态": "待签到",
                "签到时间": None,
                "可从复开号上报": True,
                "结果上报时间": None,
                "创建时间": now,
            }
            doc["voyages"].append(voyage)

            visit["状态"] = VISIT_PENDING_CONFIRM
            visit["确认状态"] = "待确认"
            visit["领工方式"] = norm_mode
            visit["指派船号"] = ship_code
            visit["指派船名"] = ship.get("船名")
            visit["航次号"] = voyage_no
            visit["领工时间"] = now
            visit["领工人"] = operator
            if receipt is not None:
                receipt["状态"] = VISIT_PENDING_CONFIRM
                receipt["指派船号"] = ship_code
                receipt["领工方式"] = norm_mode

            self._event(
                doc, maint_no=visit["维修编号"], kind="ASSIGN",
                title=f"值班台{norm_mode}：{ship_code} 承接回访 {visit['回访号']}",
                detail=(f"方式={norm_mode}；新建复开回访航次 {voyage_no}；"
                        + ("该船同时存在 F9 旧航次，待调度确认合并签到资格"
                           if norm_mode == "追加领工" else "该船无同设备旧航次")),
                ref=visit["回访号"], at=at,
            )

            confirmation = self._confirm_locked(doc, visit, ships, maints, at, operator) if confirm else None
            return {
                "ok": True, "idempotent": False,
                "message": (f"已为回访 {visit['回访号']} 办理{norm_mode}：{ship_code}"
                            + ("，调度确认后旧航次与新回访仅保留一份可签到资格" if confirm else "，待调度确认")),
                "receipt": self._receipt_view(
                    doc, receipt or {}, ships,
                    maint or self._resolve_maintenance(maints, maint_no=visit["维修编号"]),
                ),
                "visit": self._visit_view(visit),
                "assignment": self._assignment_view(visit, doc),
                "confirmation": confirmation,
            }

    def claim(
        self,
        *,
        receipt_no: str,
        ship_no: str,
        operator: str = "船只调度",
        at: str | None = None,
    ) -> dict[str, Any]:
        """船只调度按复开调度回执领取回访（认领入口）。"""
        receipt, visit = self._resolve_ref(self._doc(), receipt_no)
        if visit is None:
            raise DispatchError(f"复开调度回执不存在：{receipt_no}")
        return self.assign(
            ref=receipt["复开号"] if receipt else receipt_no,
            ship_no=ship_no,
            mode="调度认领",
            operator=operator,
            confirm=True,
            at=at,
        )

    @staticmethod
    def _assignment_view(visit: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
        voyage = next((v for v in doc["voyages"] if v.get("航次号") == visit.get("航次号")), None)
        return {
            "回访号": visit.get("回访号"),
            "复开号": visit.get("复开号"),
            "领工方式": visit.get("领工方式"),
            "指派船号": visit.get("指派船号"),
            "指派船名": visit.get("指派船名"),
            "回访航次号": visit.get("航次号"),
            "确认状态": visit.get("确认状态"),
            "可签到资格": [v["航次号"] for v in doc["voyages"]
                         if v.get("回访号") == visit.get("回访号") and v.get("签到资格")],
            "航次": ReopenDispatchService._voyage_view(voyage) if voyage else None,
        }

    def _confirmation_view(self, doc: dict[str, Any], visit: dict[str, Any]) -> dict[str, Any]:
        scoped = self._scoped_voyages(doc, visit)
        signable = [v["航次号"] for v in scoped if v.get("签到资格")]
        return {
            "确认状态": visit.get("确认状态"),
            "调度确认说明": visit.get("调度确认说明"),
            "唯一可签到航次": visit.get("有效签到航次号"),
            "可签到资格数": len(signable),
            "可签到航次": signable,
            "资格清单": [self._voyage_view(v) for v in scoped],
        }

    @staticmethod
    def _scoped_voyages(doc: dict[str, Any], visit: dict[str, Any]) -> list[dict[str, Any]]:
        """本次领工涉及的资格集合：新回访航次 + 同船同维修编号的旧航次。"""
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for v in doc["voyages"]:
            in_new = v.get("回访号") == visit.get("回访号")
            in_old = (
                v.get("船号") == visit.get("指派船号")
                and v.get("维修编号") == visit.get("维修编号")
                and not v.get("复开号")
            )
            if (in_new or in_old) and v.get("航次号") not in seen:
                seen.add(v["航次号"])
                result.append(v)
        return result

    def _confirm_locked(
        self,
        doc: dict[str, Any],
        visit: dict[str, Any],
        ships: list[dict[str, Any]],
        maints: list[dict[str, Any]],
        at: str | None,
        operator: str,
    ) -> dict[str, Any]:
        if not visit.get("指派船号") or not visit.get("航次号"):
            raise DispatchError("回访尚未领工，无法进行调度确认")
        now = _now(at)
        new_no = visit["航次号"]
        new_v = next((v for v in doc["voyages"] if v.get("航次号") == new_no), None)
        if new_v is None:
            raise DispatchError(f"回访航次 {new_no} 不存在，无法确认")

        scoped = self._scoped_voyages(doc, visit)
        old_v = next((v for v in scoped if v.get("航次号") != new_no and not v.get("复开号")), None)
        if old_v is None:
            ship = self._find_ship(ships, visit["指派船号"])
            maint = self._resolve_maintenance(maints, maint_no=visit["维修编号"])
            if ship is not None and maint is not None:
                old_v = self._ensure_old_voyage(doc, ship, maint, at=at)
                scoped = self._scoped_voyages(doc, visit)

        # 核心不变量：旧航次与新回访在调度确认后只留一份可签到资格。
        if visit.get("领工方式") == "追加领工" and old_v is not None:
            if self._voyage_returned(old_v):
                old_v["签到资格"] = False
                old_v["签到状态"] = f"旧航次 {old_v['航次号']} 已真实返航，签到资格关闭；复开回访由 {new_no} 承接"
                decision = (f"追加领工确认：旧航次 {old_v['航次号']} 已返航不可签到，"
                            f"新回访航次 {new_no} 为唯一可签到资格")
            else:
                old_v["签到资格"] = False
                old_v["签到状态"] = f"调度确认：签到资格并入复开回访航次 {new_no}，旧航次不再单独签到"
                old_v["资格合并到"] = new_no
                decision = (f"追加领工确认：旧航次 {old_v['航次号']} 与新回访 {new_no} 合并，"
                             f"仅保留 {new_no} 一份可签到资格")
        else:
            decision = f"{visit.get('领工方式') or '领工'}确认：复开回访航次 {new_no} 为唯一可签到资格"
            for v in scoped:
                if v.get("航次号") == new_no:
                    continue
                if self._voyage_returned(v):
                    v["签到资格"] = False
                    v["签到状态"] = f"航次 {v['航次号']} 已真实返航，签到资格关闭"
                elif v.get("签到资格"):
                    v["签到资格"] = False
                    v["签到状态"] = f"调度确认：本回访由 {new_no} 承接，{v['航次号']} 不提供复开签到"
                    v["资格合并到"] = new_no

        new_v["签到资格"] = True
        new_v["签到状态"] = "可签到（本回访唯一签到资格）"
        new_v.setdefault("状态", "待作业")

        signable = [v["航次号"] for v in self._scoped_voyages(doc, visit) if v.get("签到资格")]
        if len(signable) != 1 or signable[0] != new_no:
            # 防御性兜底：任何异常重复资格都收敛到新回访航次。
            for v in self._scoped_voyages(doc, visit):
                v["签到资格"] = v.get("航次号") == new_no
            signable = [new_no]

        visit["状态"] = VISIT_READY
        visit["确认状态"] = "已确认"
        visit["调度确认时间"] = now
        visit["调度确认人"] = operator
        visit["有效签到航次号"] = new_no
        visit["唯一可签到航次"] = new_no
        visit["可签到资格数"] = 1
        visit["调度确认说明"] = decision
        receipt = next((r for r in doc["receipts"] if r.get("回执号") == visit.get("回执号")), None)
        if receipt is not None:
            receipt["状态"] = VISIT_READY
            receipt["唯一签到航次"] = new_no

        self._event(
            doc, maint_no=visit["维修编号"], kind="CONFIRM",
            title="调度确认：签到资格唯一化",
            detail=f"{decision}；可签到资格={signable}",
            ref=visit["回访号"], at=at,
        )
        return self._confirmation_view(doc, visit)

    def confirm_dispatch(
        self, *, ref: str, operator: str = "值班台", at: str | None = None
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE, SHIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            _, visit = self._resolve_ref(doc, ref)
            if visit is None:
                raise DispatchError(f"未找到回访待办：{ref}")
            if not visit.get("指派船号"):
                raise DispatchError("回访尚未领工，不能调度确认")
            if visit.get("确认状态") == "已确认":
                info = self._confirmation_view(doc, visit)
                self._event(doc, maint_no=visit["维修编号"], kind="CONFIRM_REPLAY",
                            title="调度确认重复提交，返回已确认资格",
                            detail=visit.get("调度确认说明") or "", ref=visit["回访号"], at=at)
                return {"ok": True, "idempotent": True,
                        "message": "调度已确认，旧航次与新回访仍只有一份可签到资格",
                        "visit": self._visit_view(visit), "confirmation": info}
            info = self._confirm_locked(doc, visit, tx.data[SHIP_MODULE], tx.data[EQUIP_MODULE], at, operator)
            return {"ok": True, "idempotent": False,
                    "message": visit["调度确认说明"], "visit": self._visit_view(visit),
                    "confirmation": info}

    # ------------------------------------------------------------ 返航回执
    def submit_return_receipt(
        self,
        *,
        ship_no: str,
        voyage_no: str | None = None,
        return_time: str | None = None,
        at: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE, SHIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            ships = tx.data[SHIP_MODULE]
            ship = self._find_ship(ships, ship_no)
            if ship is None:
                raise DispatchError(f"未找到船只：{ship_no}")
            ship_code = str(ship.get("船号") or ship.get("船舶编号") or ship_no).strip()
            now = _now(at)
            rt = return_time or now

            voyage = None
            if voyage_no:
                voyage = next((v for v in doc["voyages"] if v.get("航次号") == str(voyage_no)), None)
                if voyage is None:
                    raise DispatchError(f"未找到航次：{voyage_no}")
            else:
                related = [v for v in doc["voyages"] if v.get("船号") == ship_code]
                # 默认对应原派修船的首次维修旧航次（已登记返航计划、真实回执稍后抵达）。
                voyage = next(
                    (v for v in related
                     if "旧航次" in str(v.get("角色") or "") and not self._voyage_returned(v)),
                    None,
                )
                if voyage is None:
                    voyage = next((v for v in related if not self._voyage_returned(v)), None)
                if voyage is None:
                    maint = self._resolve_maintenance(
                        tx.data[EQUIP_MODULE], maint_no=ship.get("关联维修编号") or None,
                        device_no=ship.get("关联设备") or None,
                    )
                    if maint is not None:
                        voyage = self._ensure_old_voyage(doc, ship, maint, at=at)

            if voyage is None:
                raise DispatchError(f"船只 {ship_code} 没有可登记返航回执的航次")

            voyage["实际返航时间"] = rt
            voyage["状态"] = "已返航"
            voyage["签到资格"] = False
            voyage["签到状态"] = "已提交真实返航回执，船只已离开作业点，签到资格关闭"
            voyage["返航回执时间"] = now
            if note:
                voyage["返航备注"] = note

            # 关键不变量：只写「实际返航时间」，绝不清空/覆盖已登记的「返航时间/计划返航时间」。
            ship["实际返航时间"] = rt
            ship["在航状态"] = "已真实返航"
            ship["当前位置"] = "已返回码头"
            # 注意：ship["返航时间"] 保持原值（B2 的计划返航时间）。

            self._event(
                doc, maint_no=str(voyage.get("维修编号") or ""), kind="RETURN_RECEIPT",
                title=f"{ship_code} 真实返航回执抵达",
                detail=(f"航次 {voyage['航次号']} 实际返航时间 {rt}；"
                        f"登记的返航时间 {ship.get('返航时间') or ship.get('计划返航时间')} 保留；"
                        "旧航次签到资格关闭，复开回访新航次不受影响"),
                ref=voyage["航次号"], at=at,
            )
            return {
                "ok": True,
                "message": (f"已登记 {ship_code} 真实返航回执（{rt}）；"
                            f"原登记返航时间 {ship.get('返航时间') or ship.get('计划返航时间')} 未被清除"),
                "ship": dict(ship),
                "voyage": self._voyage_view(voyage),
            }

    # ------------------------------------------------------------ 签到
    def sign_in(
        self,
        *,
        ref: str | None = None,
        voyage_no: str | None = None,
        ship_no: str | None = None,
        at: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE]) as tx:
            doc = self._flow_doc(tx)
            visit = None
            receipt = None
            if ref:
                receipt, visit = self._resolve_ref(doc, ref)
            target_no = voyage_no or (visit or {}).get("有效签到航次号") or (visit or {}).get("航次号")
            if not target_no:
                raise DispatchError("缺少签到航次：请提供复开号/回访号或航次号")
            voyage = next((v for v in doc["voyages"] if v.get("航次号") == str(target_no)), None)
            if voyage is None:
                raise DispatchError(f"未找到航次：{target_no}")
            if ship_no:
                code = str(ship_no).strip()
                if str(voyage.get("船号") or "") != code:
                    raise DispatchError(f"航次 {target_no} 属于 {voyage.get('船号')}，与签到船 {code} 不一致")
            if self._voyage_returned(voyage):
                raise DispatchError(
                    f"航次 {target_no} 已于 {voyage.get('实际返航时间')} 真实返航，"
                    "船只已离开作业点，不能再签到"
                )
            if not voyage.get("签到资格"):
                valid = (visit or {}).get("有效签到航次号")
                hint = f"；本次复开回访唯一可签到航次为 {valid}" if valid else ""
                raise DispatchError(
                    f"航次 {target_no} 不是当前唯一可签到资格（{voyage.get('签到状态') or '资格已失效'}）{hint}"
                )
            now = _now(at)
            voyage["签到状态"] = "已签到"
            voyage["签到时间"] = now
            if visit is not None and visit.get("状态") in (VISIT_READY, VISIT_PENDING_CONFIRM):
                visit["状态"] = VISIT_IN_PROGRESS
            self._event(
                doc, maint_no=str(voyage.get("维修编号") or ""), kind="SIGN_IN",
                title=f"{voyage.get('船号')} 航次 {target_no} 签到",
                detail="通过调度确认后保留的唯一签到资格签到", ref=target_no, at=at,
            )
            return {
                "ok": True, "message": f"签到成功：{target_no}（{voyage.get('船号')}）",
                "voyage": self._voyage_view(voyage),
                "visit": self._visit_view(visit) if visit else None,
            }

    # ------------------------------------------------------------ 回访结果上报
    def submit_visit_result(
        self,
        *,
        ref: str,
        voyage_no: str | None = None,
        ship_no: str | None = None,
        result: str = "回访完成，F9 浮标在线、验收正常",
        acceptance: str = "合格",
        operator: str = "回访船",
        at: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            _, visit = self._resolve_ref(doc, ref)
            if visit is None:
                raise DispatchError(f"未找到复开回访：{ref}")
            if visit.get("状态") == VISIT_ARCHIVED:
                raise DispatchError(f"回访 {visit.get('回访号')} 已归档，不能重复上报")
            receipt = self._receipt_for_visit(doc, visit) or {}
            target_no = voyage_no or visit.get("有效签到航次号") or visit.get("航次号")
            voyage = next((v for v in doc["voyages"] if v.get("航次号") == str(target_no)), None)
            if voyage is None:
                raise DispatchError(f"未找到回访航次：{target_no}")
            if ship_no and str(voyage.get("船号") or "") != str(ship_no).strip():
                raise DispatchError("上报船与回访航次所属船不一致")
            # 只能从原复开号对应的新回访航次上报；旧航次（首次维修）不能顶替。
            if str(voyage.get("复开号") or "") != str(visit.get("复开号") or "") or not voyage.get("可从复开号上报"):
                valid = visit.get("有效签到航次号") or visit.get("航次号")
                raise DispatchError(
                    f"航次 {voyage['航次号']} 属于首次维修旧航次/其它任务，"
                    f"不能从原复开号 {visit.get('复开号')} 上报回访结果；"
                    f"应使用复开回访航次 {valid}"
                )
            now = _now(at)
            visit["回访结果"] = result
            visit["验收结论"] = acceptance
            visit["回访人"] = operator
            visit["完成时间"] = now
            visit["状态"] = VISIT_DONE
            voyage["回访结果"] = result
            voyage["验收结论"] = acceptance
            voyage["结果上报时间"] = now
            if voyage.get("状态") == "待作业":
                voyage["状态"] = "已完成"
            if receipt is not None:
                receipt["状态"] = VISIT_DONE
            self._event(
                doc, maint_no=visit["维修编号"], kind="VISIT_RESULT",
                title="回访结果从原复开号上报",
                detail=(f"航次 {voyage['航次号']} 经复开号 {visit['复开号']} 上报；"
                        f"验收结论：{acceptance}；结果：{result}"),
                ref=visit["回访号"], at=at,
            )
            return {
                "ok": True,
                "message": f"回访结果已通过航次 {voyage['航次号']} 从复开号 {visit['复开号']} 上报，回访已做完，可归档",
                "visit": self._visit_view(visit),
                "voyage": self._voyage_view(voyage),
                "receipt": dict(receipt),
            }

    # ------------------------------------------------------------ 归档（做完才可）
    def archive_visit(
        self, *, ref: str, operator: str = "值班台", at: str | None = None
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            maints = tx.data[EQUIP_MODULE]
            _, visit = self._resolve_ref(doc, ref)
            if visit is None:
                raise DispatchError(f"未找到复开回访：{ref}")
            if visit.get("状态") == VISIT_ARCHIVED:
                return {
                    "ok": True, "idempotent": True,
                    "message": f"回访 {visit.get('回访号')} 已归档",
                    "visit": self._visit_view(visit),
                }
            if visit.get("状态") != VISIT_DONE or not visit.get("回访结果"):
                raise DispatchError(
                    "回访只有做完才可归档：请先提交回访结果与验收结论"
                    f"（当前状态：{visit.get('状态')}）"
                )
            now = _now(at)
            visit["状态"] = VISIT_ARCHIVED
            visit["归档时间"] = now
            visit["归档人"] = operator
            receipt = self._receipt_for_visit(doc, visit)
            if receipt is not None:
                receipt["状态"] = VISIT_ARCHIVED
            maint = self._resolve_maintenance(maints, maint_no=visit["维修编号"])
            if maint is not None:
                maint["status"] = "已确认"
                maint["pending"] = False
                maint["复开状态"] = VISIT_ARCHIVED
                maint["最后归档回访号"] = visit["回访号"]
                for episode in maint.get("复开记录", []):
                    if episode.get("复开号") == visit.get("复开号"):
                        episode["状态"] = VISIT_ARCHIVED
                        episode["归档时间"] = now
            self._event(
                doc, maint_no=visit["维修编号"], kind="ARCHIVE",
                title="回访完成并归档，复开链路闭环",
                detail=f"回访 {visit['回访号']} 归档；维修编号 {visit['维修编号']} 恢复已确认",
                ref=visit["回访号"], at=at,
            )
            return {
                "ok": True, "idempotent": False,
                "message": f"回访 {visit['回访号']} 已归档，复开调度链路闭环",
                "visit": self._visit_view(visit),
                "receipt": dict(receipt) if receipt else None,
                "maintenance": maint,
            }

    # ------------------------------------------------------------ 首次回执补交
    def submit_first_receipt(
        self,
        *,
        maint_no: str | None = None,
        maintenance_id: Any = None,
        device_no: str | None = None,
        receipt_no: str | None = None,
        ship_no: str | None = None,
        voyage_no: str | None = None,
        items: list[dict[str, Any]] | None = None,
        content: str | None = None,
        handed_at: str | None = None,
        submitted_at: str | None = None,
        late: bool = True,
        operator: str = "B2",
        at: str | None = None,
    ) -> dict[str, Any]:
        with store.transaction([FLOW_MODULE, EQUIP_MODULE, SHIP_MODULE]) as tx:
            doc = self._flow_doc(tx)
            maints = tx.data[EQUIP_MODULE]
            maint = self._resolve_maintenance(
                maints, maintenance_id=maintenance_id, maint_no=maint_no, device_no=device_no,
            )
            if maint is None:
                raise DispatchError(f"未找到维修记录：{maint_no or maintenance_id or device_no}")
            maint_no = self._maint_no_of(maint)
            device = self._device_of(maint)
            first_info = maint.get("首次维修") or {}

            existing = next(
                (r for r in doc["first_receipts"]
                 if r.get("维修编号") == maint_no
                 and (receipt_no and r.get("回执号") == receipt_no or r.get("轮次") == "首次换件")),
                None,
            )
            if existing is not None:
                self._event(doc, maint_no=maint_no, kind="FIRST_RECEIPT_REPLAY",
                            title="首次维修回执重复提交，幂等返回",
                            detail=f"首次回执 {existing.get('回执号')} 已登记，复开记录不因此结案",
                            ref=existing.get("回执号"), at=at)
                active = self._active_visit_for_maint(doc, maint_no)
                return {
                    "ok": True, "idempotent": True,
                    "message": "午前首次维修回执已登记，重复提交未产生新单据；复开仍保持进行中",
                    "receipt": dict(existing),
                    "reopen_active": active is not None,
                    "active_visit": self._visit_view(active) if active else None,
                }

            now = _now(at or submitted_at)
            final_no = receipt_no or f"WXRC-{device}-01"
            record = {
                "id": len(doc["first_receipts"]) + 1,
                "回执号": final_no,
                "类型": "首次维修回执",
                "轮次": "首次换件",
                "维修编号": maint_no,
                "设备编号": device,
                "设备名称": maint.get("设备名称"),
                "船号": ship_no or first_info.get("作业船号") or maint.get("原派修船") or "",
                "航次号": voyage_no or first_info.get("航次号") or "",
                "换件明细": items if items is not None else (first_info.get("换件明细") or []),
                "维修内容": content or first_info.get("维修内容") or "午前现场换件维修",
                "交回时间": handed_at or first_info.get("交回时间") or "",
                "提交时间": submitted_at or now,
                "补交": bool(late),
                "提交人": operator,
                "状态": "已登记",
                "关联复开号": (self._active_visit_for_maint(doc, maint_no) or {}).get("复开号"),
                "结案效力": "首次维修回执仅证明首次换件与交回，不能结案复开回访",
            }
            doc["first_receipts"].append(record)
            first_info["首次回执已提交"] = True
            first_info["首次回执号"] = final_no
            maint["首次维修"] = first_info

            active = self._active_visit_for_maint(doc, maint_no)
            self._event(
                doc, maint_no=maint_no, kind="FIRST_RECEIPT",
                title="补交午前首次维修回执",
                detail=(f"回执 {final_no}（{record['船号']} / {record['航次号']}）归入同一维修编号；"
                        f"首次换件 {len(record['换件明细'])} 项可追查；"
                        f"当前复开 {active.get('复开号') if active else '无'} 与回访待办保持开放，未被首次回执结案"),
                ref=final_no, at=at,
            )
            return {
                "ok": True, "idempotent": False,
                "message": (f"首次维修回执 {final_no} 已补交并挂到维修编号 {maint_no}；"
                            "可追查首次换件，但复开记录不会被首次回执直接结案"),
                "receipt": record,
                "reopen_active": active is not None,
                "active_visit": self._visit_view(active) if active else None,
                "maintenance": maint,
            }

    # ------------------------------------------------------------ 查询/看板
    def board(self) -> dict[str, Any]:
        doc = self._doc()
        ships = store.rows(SHIP_MODULE)
        maints = store.rows(EQUIP_MODULE)
        status_counter = Counter(v.get("状态") for v in doc["visits"])
        todos = [
            self._visit_view(v) for v in doc["visits"]
            if v.get("状态") in (VISIT_TODO, VISIT_PENDING_CONFIRM)
        ]
        active_refs = {v.get("复开号") for v in doc["visits"] if v.get("状态") != VISIT_ARCHIVED}
        receipt_views = [
            self._receipt_view(doc, r, ships,
                               next((m for m in maints if m.get("维修编号") == r.get("维修编号")), None))
            for r in reversed(doc["receipts"])
        ]
        ship_summary = [
            {
                "船号": s.get("船号") or s.get("船舶编号"),
                "船名": s.get("船名"),
                "在航状态": s.get("在航状态"),
                "当前位置": s.get("当前位置"),
                "计划返航时间": s.get("计划返航时间") or s.get("返航时间"),
                "实际返航时间": s.get("实际返航时间") or None,
                "回访资格": _truthy(s.get("回访资格"), True),
                "资质齐全": _truthy(s.get("资质齐全"), True),
                "领工状态": s.get("领工状态"),
            }
            for s in ships if s.get("船号") in ("B2", "B3") or s.get("回访资格") is not None
        ]
        return {
            "ok": True,
            "标题": "复开回访调度看板",
            "待办理回访数": len(todos),
            "进行中复开数": len(active_refs),
            "状态统计": dict(status_counter),
            "调度待办": todos,
            "复开调度回执": receipt_views,
            "重点船只": ship_summary,
        }

    def list_receipts(
        self, *, maint_no: str | None = None, device_no: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        doc = self._doc()
        ships = store.rows(SHIP_MODULE)
        maints = store.rows(EQUIP_MODULE)
        result = []
        for receipt in doc["receipts"]:
            if maint_no and receipt.get("维修编号") != maint_no:
                continue
            if device_no and receipt.get("设备编号") != device_no:
                continue
            if status and receipt.get("状态") != status:
                continue
            maint = next((m for m in maints if m.get("维修编号") == receipt.get("维修编号")), None)
            result.append(self._receipt_view(doc, receipt, ships, maint))
        return result

    def get_receipt(self, ref: str) -> dict[str, Any]:
        doc = self._doc()
        receipt, visit = self._resolve_ref(doc, ref)
        if receipt is None:
            raise DispatchError(f"复开调度回执不存在：{ref}")
        ships = store.rows(SHIP_MODULE)
        maints = store.rows(EQUIP_MODULE)
        maint = next((m for m in maints if m.get("维修编号") == receipt.get("维修编号")), None)
        view = self._receipt_view(doc, receipt, ships, maint)
        view["追溯"] = self.trace(receipt.get("维修编号"))
        view["资格清单"] = self._confirmation_view(doc, visit) if visit else None
        return {"ok": True, "receipt": view, "visit": self._visit_view(visit) if visit else None}

    def list_todos(self, *, status: str | None = None) -> list[dict[str, Any]]:
        doc = self._doc()
        visits = doc["visits"]
        if status:
            visits = [v for v in visits if v.get("状态") == status]
        return [self._visit_view(v) for v in reversed(visits)]

    def candidates(self, ref: str) -> dict[str, Any]:
        doc = self._doc()
        receipt, visit = self._resolve_ref(doc, ref)
        if receipt is None and visit is None:
            raise DispatchError(f"未找到复开单：{ref}")
        ref_for_maint = (receipt or visit or {}).get("维修编号")
        maint = next((m for m in store.rows(EQUIP_MODULE) if m.get("维修编号") == ref_for_maint), None)
        ships = store.rows(SHIP_MODULE)
        candidates = self._candidate_ships(ships, maint, doc, visit)
        return {
            "ok": True,
            "复开号": (receipt or visit or {}).get("复开号"),
            "回执号": (receipt or visit or {}).get("回执号"),
            "维修编号": ref_for_maint,
            "设备编号": (receipt or visit or {}).get("设备编号"),
            "能接手的人": candidates,
            "candidates": candidates,
            "available_ships": candidates,
            "可接手人数": sum(1 for c in candidates if c["可到场接手"]),
        }

    def takeover(
        self, *, maint_no: str | None = None, ref: str | None = None
    ) -> dict[str, Any]:
        """机务在返航请求与复开同窗时查询：能接手的人，或带明确认领入口的待调度事项。"""
        doc = self._doc()
        receipt = visit = None
        if ref:
            receipt, visit = self._resolve_ref(doc, ref)
        if receipt is None and maint_no:
            visit = self._active_visit_for_maint(doc, maint_no)
            receipt = self._receipt_for_visit(doc, visit) if visit else None
        if receipt is None:
            # 退而求其次：最新一条待调度回访。
            todo = next((v for v in reversed(doc["visits"]) if v.get("状态") == VISIT_TODO), None)
            if todo:
                visit = todo
                receipt = self._receipt_for_visit(doc, todo)
        if receipt is None and visit is None:
            return {
                "ok": True,
                "能接手的人": [],
                "可接手人数": 0,
                "待调度事项": None,
                "认领入口": None,
                "提示": "当前没有进行中的复开回访；可先在设备维护记录上执行「复开」",
            }
        target_ref = receipt.get("复开号") if receipt else visit.get("复开号")
        candidate_data = self.candidates(target_ref)
        todo_view = self._visit_view(visit) if visit else None
        claim_entry = (todo_view or {}).get("认领入口")
        return {
            "ok": True,
            "复开号": target_ref,
            "维修编号": (receipt or visit).get("维修编号"),
            "设备编号": (receipt or visit).get("设备编号"),
            "能接手的人": candidate_data["能接手的人"],
            "candidates": candidate_data["能接手的人"],
            "可接手人数": candidate_data["可接手人数"],
            "待调度事项": todo_view,
            "todo": todo_view,
            "claim_entry": claim_entry,
            "认领入口": claim_entry,
            "提示": (
                "存在可到场且资质齐全的船只，可由值班台领工或船只调度按回执认领"
                if candidate_data["可接手人数"] > 0
                else "暂无可立即到场的船只；待调度事项仍挂在调度待办，可通过认领入口后续认领"
            ),
        }

    def trace(self, maint_no: str) -> dict[str, Any]:
        maint = next((m for m in store.rows(EQUIP_MODULE) if m.get("维修编号") == maint_no), None)
        doc = self._doc()
        first_receipts = [dict(r) for r in doc["first_receipts"] if r.get("维修编号") == maint_no]
        receipts = [dict(r) for r in doc["receipts"] if r.get("维修编号") == maint_no]
        visits = [self._visit_view(v) for v in doc["visits"] if v.get("维修编号") == maint_no]
        voyages = [self._voyage_view(v) for v in doc["voyages"] if v.get("维修编号") == maint_no]
        events = [dict(e) for e in doc["events"] if e.get("维修编号") == maint_no]
        events.sort(key=lambda e: (str(e.get("时间") or ""), int(e.get("id") or 0)))
        return {
            "ok": True,
            "维修编号": maint_no,
            "维修记录": maint,
            "首次换件": (maint or {}).get("首次维修"),
            "验收记录": (maint or {}).get("验收记录"),
            "首次维修回执": first_receipts,
            "复开记录": [
                {
                    "复开号": r.get("复开号"),
                    "回执号": r.get("回执号"),
                    "复开原因": r.get("复开原因"),
                    "复开时间": r.get("复开时间"),
                    "机务": r.get("机务"),
                    "状态": r.get("状态"),
                }
                for r in receipts
            ],
            "回访任务": visits,
            "航次与资格": voyages,
            "事件流水": events,
        }

    def reportable_voyages(self, ref: str) -> dict[str, Any]:
        doc = self._doc()
        receipt, visit = self._resolve_ref(doc, ref)
        if receipt is None and visit is None:
            raise DispatchError(f"未找到复开单：{ref}")
        receipt_no = (receipt or visit or {}).get("复开号")
        maint_no = (receipt or visit or {}).get("维修编号")
        assigned = (visit or {}).get("指派船号")
        items = []
        for v in doc["voyages"]:
            if v.get("复开号") == receipt_no or (
                v.get("维修编号") == maint_no and (not assigned or v.get("船号") == assigned)
            ):
                can_report = bool(v.get("复开号") == receipt_no and v.get("可从复开号上报"))
                item = self._voyage_view(v)
                item["能否从原复开号上报结果"] = can_report
                items.append(item)
        reportable = [v["航次号"] for v in items if v["能否从原复开号上报结果"]]
        return {
            "ok": True,
            "复开号": receipt_no,
            "原复开号": receipt_no,
            "维修编号": maint_no,
            "当前指派船": assigned,
            "可上报航次号": reportable,
            "唯一可签到航次": (visit or {}).get("有效签到航次号"),
            "航次": items,
            "结论": (
                f"只有复开回访航次 {reportable[0]} 能从原复开号 {receipt_no} 上报结果"
                if len(reportable) == 1
                else f"可上报航次：{reportable}"
            ),
        }

    def qualifications(self, ref: str) -> dict[str, Any]:
        doc = self._doc()
        _, visit = self._resolve_ref(doc, ref)
        if visit is None:
            raise DispatchError(f"未找到回访：{ref}")
        return {"ok": True, "复开号": visit.get("复开号"), **self._confirmation_view(doc, visit)}

    # ------------------------------------------------------------ 统一命令入口
    def command(self, body: dict[str, Any]) -> dict[str, Any]:
        """供 ``POST /api/reopen/action`` 之类的统一命令口按中文动作名分派。"""
        action = str(body.get("action") or "").strip()
        params = {k: v for k, v in body.items() if k != "action"}
        ref = params.get("复开号") or params.get("回执号") or params.get("回访号") or params.get("ref")
        if action in ("复开", "复开维修", "申请复开", "复开调度", "重新复开", "复开设备"):
            return self.reopen(
                maintenance_id=params.get("维修记录id") or params.get("entry_id"),
                maint_no=params.get("维修编号"), device_no=params.get("设备编号"),
                reason=params.get("原因") or params.get("复开原因") or "",
                operator=params.get("机务") or "机务", idem_key=params.get("幂等键"),
                at=params.get("时间"),
            )
        if action in ("补交首次回执", "提交首次维修回执", "首次维修回执"):
            return self.submit_first_receipt(
                maint_no=params.get("维修编号"), maintenance_id=params.get("维修记录id"),
                device_no=params.get("设备编号"), receipt_no=params.get("回执号"),
                ship_no=params.get("船号"), voyage_no=params.get("航次号"),
                items=params.get("换件明细"), content=params.get("维修内容"),
                handed_at=params.get("交回时间"), submitted_at=params.get("提交时间"),
                late=params.get("补交", True), operator=params.get("提交人") or "B2",
                at=params.get("时间"),
            )
        if action in ("追加领工", "追加派工", "追加派船"):
            return self.assign(ref=ref or "", ship_no=params.get("船号") or "",
                               mode="追加领工", operator=params.get("调度员") or "值班台",
                               confirm=params.get("confirm", True), at=params.get("时间"))
        if action in ("独立领工", "独立派工"):
            return self.assign(ref=ref or "", ship_no=params.get("船号") or "",
                               mode="独立领工", operator=params.get("调度员") or "值班台",
                               confirm=params.get("confirm", True), at=params.get("时间"))
        if action in ("领取回访", "认领回访", "按回执领取", "认领"):
            return self.claim(receipt_no=ref or params.get("receipt_no") or "",
                              ship_no=params.get("船号") or "",
                              operator=params.get("操作员") or "船只调度", at=params.get("时间"))
        if action in ("调度确认", "确认调度", "确认领工"):
            return self.confirm_dispatch(ref=ref or "", operator=params.get("调度员") or "值班台",
                                         at=params.get("时间"))
        if action in ("提交真实返航回执", "返航回执", "提交返航回执", "登记真实返航"):
            return self.submit_return_receipt(
                ship_no=params.get("船号") or "", voyage_no=params.get("航次号"),
                return_time=params.get("返航时间"), at=params.get("时间"), note=params.get("备注"))
        if action in ("签到", "签到打卡", "到岗签到", "打卡签到"):
            return self.sign_in(ref=ref, voyage_no=params.get("航次号"),
                                ship_no=params.get("船号"), at=params.get("时间"))
        if action in ("提交回访结果", "上报回访结果", "回访上报", "回访结果上报"):
            return self.submit_visit_result(
                ref=ref or "", voyage_no=params.get("航次号"), ship_no=params.get("船号"),
                result=params.get("回访结果") or "回访完成", acceptance=params.get("验收结论") or "合格",
                operator=params.get("回访人") or "回访船", at=params.get("时间"))
        if action in ("归档回访", "回访归档", "确认归档", "归档"):
            return self.archive_visit(ref=ref or "", operator=params.get("归档人") or "值班台",
                                     at=params.get("时间"))
        raise DispatchError(f"复开调度不支持动作：{action}")


reopen_dispatch = ReopenDispatchService()
