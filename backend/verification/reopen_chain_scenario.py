"""复开回访链路场景回归测试 —— 浮标 F9 / B2 / B3 全叙事不变量。

覆盖用户需求中的每一条关键规则：
- 复开生成复开调度回执 + 调度待办，同一维修编号可追查首次换件与复开原因；
- 重复点击/中断重试幂等：一份待办、不向同一船重复发单；
- B2 追加领工 vs B3 独立领工，调度确认后旧航次与新回访只剩一份可签到资格；
- B2 真实返航回执在领工后抵达：返航时间不清空、旧航次离开后不可签到；
- 只有复开回访新航次能从原复开号上报结果；
- 补交的首次维修回执不结案复开；回访做完才能归档；
- 机务同窗查询能查到可接手船只或带认领入口的待调度事项；
- 通用动作接口（/api/{module}/{id}/actions）与专用 /api/reopen 接口双契约。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

# 模块导入即固定独立数据库，保证与同进程内其它测试类共享 store 单例时也不串数据。
_TMP = tempfile.mkdtemp(prefix="reopen_chain_test_")
os.environ["WORKBENCH_DB"] = str(Path(_TMP) / "reopen_chain.sqlite3")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)

MAINT_NO = "WX-F9-20261205-01"
REOPEN_NO = "FK-F9-20261205-01"
OLD_VOYAGE = "VY-B2-20261205-AM"


class ReopenB2ChainTests(unittest.TestCase):
    """按叙事顺序走完 F9 第一次复开：B2 追加领工 → 真实返航 → 上报 → 归档。"""

    # 由 test_05 从确认回执中动态记录唯一签到航次，避免依赖全局航次序号。
    new_voyage: str | None = None

    @classmethod
    def setUpClass(cls):
        cls.client = client

    def _post_action(self, module: str, entry_id: int, payload: dict):
        return self.client.post(f"/api/{module}/{entry_id}/actions", json=payload)

    def test_01_seed_scenario_fixtures(self):
        f9 = self.client.get("/api/equip_maint/6").json()
        self.assertEqual(f9["维修编号"], MAINT_NO)
        self.assertEqual(f9["设备编号"], "F9")
        parts = [item["部件"] for item in f9["首次维修"]["换件明细"]]
        self.assertEqual(parts, ["浮标通信模块", "锂电模块"])
        self.assertIn("换件", f9["首次维修"]["维修内容"])
        b2 = self.client.get("/api/ship_schedule/6").json()
        self.assertEqual(b2["船号"], "B2")
        self.assertEqual(b2["返航时间"], "2026-12-05 12:30")  # 已登记的返航计划
        self.assertEqual(b2["实际返航时间"], "")
        self.assertTrue(b2["回访资格"])
        b3 = self.client.get("/api/ship_schedule/7").json()
        self.assertEqual(b3["船号"], "B3")
        self.assertTrue(b3["资质齐全"])
        self.assertEqual(b3["领工状态"], "尚未领工")

    def test_02_reopen_creates_receipt_todo_and_is_idempotent(self):
        resp = self._post_action(
            "equip_maint", 6,
            {"action": "复开", "params": {"复开原因": "下午验收又掉线"}},
        )
        data = resp.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["entry"]["status"], "复开")
        self.assertEqual(data["entry"]["最新复开号"], REOPEN_NO)
        self.assertIn(REOPEN_NO, data["message"])

        # 复开调度回执可查，且带回访待办与认领入口。
        receipt = self.client.get(f"/api/reopen/receipts/{REOPEN_NO}").json()
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["receipt"]["复开原因"], "下午验收又掉线")
        self.assertEqual(receipt["visit"]["状态"], "待调度")
        self.assertIn("/api/reopen/claim/", receipt["visit"]["认领入口"]["路径"])

        # 同一次掉线重复点击（顶层原因字段，模拟不同客户端报文）→ 幂等返回同一张单。
        again = self._post_action(
            "equip_maint", 6,
            {"action": "复开", "复开原因": "下午验收又掉线"},
        ).json()
        self.assertTrue(again["ok"])
        self.assertTrue(again["entry"]["复开调度回执"]["幂等返回"])
        board = self.client.get("/api/reopen/board").json()
        f9_receipts = [r for r in board["复开调度回执"] if r.get("维修编号") == MAINT_NO]
        self.assertEqual(len(f9_receipts), 1)
        # 待办按状态过滤，避免与同库其它场景的已归档单混淆。
        todos = self.client.get("/api/reopen/todos", params={"status": "待调度"}).json()["items"]
        f9_todos = [t for t in todos if t.get("维修编号") == MAINT_NO]
        self.assertEqual(len(f9_todos), 1)
        self.assertEqual(f9_todos[0]["复开号"], REOPEN_NO)

    def test_03_takeover_shows_b2_and_b3_with_claim_entry(self):
        data = self.client.get("/api/reopen/takeover", params={"ref": REOPEN_NO}).json()
        self.assertTrue(data["ok"])
        ships = {c["船号"]: c for c in data["能接手的人"]}
        self.assertEqual(set(ships), {"B2", "B3"})
        self.assertTrue(ships["B2"]["可到场接手"])
        self.assertEqual(ships["B2"]["建议领工方式"], "追加领工")
        self.assertIn("F9", ships["B2"]["与本次回访关系"])
        self.assertTrue(ships["B3"]["可到场接手"])
        self.assertEqual(ships["B3"]["建议领工方式"], "独立领工")
        # 即使不看候选人，待调度事项也带明确认领入口。
        self.assertIsNotNone(data["待调度事项"])
        self.assertTrue(data["认领入口"]["路径"].endswith(f"/claim/{REOPEN_NO}"))

    def test_04_late_first_receipt_is_traceable_but_never_closes_reopen(self):
        resp = self.client.post("/api/reopen/first-receipt", json={
            "维修编号": MAINT_NO, "船号": "B2",
            "提交时间": "2026-12-05 16:00",
        })
        data = resp.json()
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["reopen_active"])
        self.assertEqual(data["receipt"]["回执号"], "WXRC-F9-01")
        self.assertEqual(
            [item["部件"] for item in data["receipt"]["换件明细"]],
            ["浮标通信模块", "锂电模块"],
        )

        trace = self.client.get(f"/api/reopen/trace/{MAINT_NO}").json()
        self.assertEqual(trace["维修编号"], MAINT_NO)
        self.assertEqual(len(trace["首次换件"]["换件明细"]), 2)  # 首次换件可追查
        self.assertEqual([r["复开原因"] for r in trace["复开记录"]], ["下午验收又掉线"])
        self.assertEqual(len(trace["首次维修回执"]), 1)
        kinds = [e["类型"] for e in trace["事件流水"]]
        self.assertIn("REOPEN", kinds)
        self.assertIn("FIRST_RECEIPT", kinds)

        # 补交首次回执后，复开记录与回访待办绝不被结案。
        f9 = self.client.get("/api/equip_maint/6").json()
        self.assertEqual(f9["status"], "复开")
        todo = self.client.get("/api/reopen/todos").json()["items"][0]
        self.assertEqual(todo["状态"], "待调度")

        # 首次回执重复提交同样幂等。
        dup = self.client.post("/api/reopen/first-receipt", json={"维修编号": MAINT_NO}).json()
        self.assertTrue(dup["idempotent"])
        trace2 = self.client.get(f"/api/reopen/trace/{MAINT_NO}").json()
        self.assertEqual(len(trace2["首次维修回执"]), 1)

    def test_05_b2_additional_assignment_leaves_one_signable_qualification(self):
        # 记录领工前 B2 的返航时间快照，后续任何环节都不得清空。
        b2_planned = self.client.get("/api/ship_schedule/6").json()["返航时间"]
        self.assertEqual(b2_planned, "2026-12-05 12:30")

        resp = self.client.post("/api/reopen/assign", json={
            "复开号": REOPEN_NO, "船号": "B2", "领工方式": "追加领工",
        })
        data = resp.json()
        self.assertTrue(data["ok"], data)
        conf = data["confirmation"]
        self.assertEqual(conf["可签到资格数"], 1)
        new_voyage = conf["唯一可签到航次"]
        type(self).new_voyage = new_voyage
        self.assertNotEqual(new_voyage, OLD_VOYAGE)
        self.assertTrue(new_voyage.startswith("VY-B2-"))
        signable = {v["航次号"]: v for v in conf["资格清单"] if v["签到资格"]}
        self.assertEqual(set(signable), {new_voyage})
        old = next(v for v in conf["资格清单"] if v["航次号"] == OLD_VOYAGE)
        self.assertFalse(old["签到资格"])
        self.assertIn(new_voyage, old["签到状态"])
        # 新回访航次确实挂在原复开号上且可上报。
        new_v = next(v for v in conf["资格清单"] if v["航次号"] == new_voyage)
        self.assertEqual(new_v["复开号"], REOPEN_NO)
        self.assertTrue(new_v["可从复开号上报"])

        # 中断重试/重复点击领工：同一船只返回原指派，不新增航次/发单。
        replay = self.client.post("/api/reopen/assign", json={
            "复开号": REOPEN_NO, "船号": "B2", "领工方式": "追加领工",
        }).json()
        self.assertTrue(replay["idempotent"])
        self.assertEqual(replay["confirmation"]["可签到资格数"], 1)
        rv = self.client.get("/api/reopen/reportable-voyages", params={"ref": REOPEN_NO}).json()
        self.assertEqual(len(rv["航次"]), 2)  # 旧航次 + 唯一新回访航次

        # 此时再给 B3 独立领工必须被拒绝：同一份回访不得向第二艘船发单。
        conflict = self.client.post("/api/reopen/assign", json={
            "复开号": REOPEN_NO, "船号": "B3", "领工方式": "独立领工",
        }).json()
        self.assertFalse(conflict["ok"])
        self.assertIn("已指派给 B2", conflict["message"])

        # 通用船只动作契约同样可用（带参动作经 /api/ship_schedule/6/actions）。
        gen = self._post_action("ship_schedule", 6, {
            "action": "调度确认", "params": {"复开号": REOPEN_NO},
        }).json()
        self.assertTrue(gen["ok"], gen)
        self.assertEqual(gen["entry"]["确认状态"], "已确认")

    def test_06_b2_real_return_receipt_preserves_return_time(self):
        resp = self.client.post("/api/reopen/return-receipt", json={
            "船号": "B2", "返航时间": "2026-12-05 15:40",
        })
        data = resp.json()
        self.assertTrue(data["ok"], data)
        # 真实返航回执默认对应午前旧航次。
        self.assertEqual(data["voyage"]["航次号"], OLD_VOYAGE)
        self.assertEqual(data["voyage"]["实际返航时间"], "2026-12-05 15:40")
        self.assertFalse(data["voyage"]["签到资格"])

        b2 = self.client.get("/api/ship_schedule/6").json()
        self.assertEqual(b2["返航时间"], "2026-12-05 12:30")  # 计划/登记返航时间不得清掉
        self.assertEqual(b2["计划返航时间"], "2026-12-05 12:30")
        self.assertEqual(b2["实际返航时间"], "2026-12-05 15:40")
        self.assertIn("返航", b2["在航状态"])

        # 新回访航次不受旧航次真实返航影响，仍是唯一可签到/可上报资格。
        q = self.client.get("/api/reopen/qualifications", params={"ref": REOPEN_NO}).json()
        self.assertEqual(q["可签到航次"], [self.new_voyage])

    def test_07_only_reopen_voyage_can_report_against_original_reopen_no(self):
        rv = self.client.get("/api/reopen/reportable-voyages", params={"ref": REOPEN_NO}).json()
        self.assertEqual(rv["可上报航次号"], [self.new_voyage])
        old = next(v for v in rv["航次"] if v["航次号"] == OLD_VOYAGE)
        self.assertFalse(old["能否从原复开号上报结果"])
        new = next(v for v in rv["航次"] if v["航次号"] == self.new_voyage)
        self.assertTrue(new["能否从原复开号上报结果"])

        # 尝试用旧航次从原复开号上报 → 拒绝并指明正确航次。
        bad = self.client.post("/api/reopen/result", json={
            "复开号": REOPEN_NO, "航次号": OLD_VOYAGE,
            "回访结果": "不应通过旧航次上报",
        }).json()
        self.assertFalse(bad["ok"])
        self.assertIn(REOPEN_NO, bad["message"])
        self.assertIn(self.new_voyage, bad["message"])

    def test_08_old_voyage_sign_after_departure_is_rejected(self):
        bad = self.client.post("/api/reopen/sign", json={
            "复开号": REOPEN_NO, "航次号": OLD_VOYAGE,
        }).json()
        self.assertFalse(bad["ok"])
        self.assertIn("真实返航", bad["message"])
        self.assertIn("不能再签到", bad["message"])

        # 唯一保留的新回访资格可以签到。
        ok = self.client.post("/api/reopen/sign", json={"复开号": REOPEN_NO}).json()
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["voyage"]["航次号"], self.new_voyage)
        self.assertEqual(ok["voyage"]["签到状态"], "已签到")
        visit = self.client.get(f"/api/reopen/receipts/{REOPEN_NO}").json()["visit"]
        self.assertEqual(visit["状态"], "回访中")

    def test_09_archive_requires_completion_then_closes_chain(self):
        # 未提交结果前归档必须被拒绝（本链路已在 test_08 签到但尚未上报结果）。
        early = self.client.post("/api/reopen/archive", json={"复开号": REOPEN_NO}).json()
        self.assertFalse(early["ok"])
        self.assertIn("做完才可归档", early["message"])

        done = self.client.post("/api/reopen/result", json={
            "复开号": REOPEN_NO,
            "回访结果": "复测 F9 浮标在线，通信模块与锂电模块工作正常，掉线问题消除",
            "验收结论": "合格",
        }).json()
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["visit"]["状态"], "已完成待归档")

        archived = self.client.post("/api/reopen/archive", json={"复开号": REOPEN_NO}).json()
        self.assertTrue(archived["ok"], archived)
        self.assertEqual(archived["visit"]["状态"], "已归档")
        f9 = self.client.get("/api/equip_maint/6").json()
        self.assertEqual(f9["status"], "已确认")
        self.assertEqual(f9["复开状态"], "已归档")

        # 归档幂等。
        again = self.client.post("/api/reopen/archive", json={"复开号": REOPEN_NO}).json()
        self.assertTrue(again["idempotent"])

    def test_10_second_reopen_same_number_keeps_history_and_b3_claims(self):
        # 同一维修编号再次复开（新掉线事件）→ 新复开号 -02，历史轮次仍可追查。
        r = self.client.post("/api/reopen/reopen", json={
            "维修编号": MAINT_NO, "原因": "夜间巡检发现 F9 信号再次中断",
        }).json()
        self.assertTrue(r["ok"], r)
        rk2 = r["receipt"]["复开号"]
        self.assertEqual(rk2, "FK-F9-20261205-02")
        trace = self.client.get(f"/api/reopen/trace/{MAINT_NO}").json()
        self.assertEqual(len(trace["复开记录"]), 2)
        self.assertEqual(trace["复开记录"][0]["复开号"], REOPEN_NO)
        self.assertEqual(trace["复开记录"][1]["复开号"], rk2)
        # 首次换件与首次回执仍在同一编号下。
        self.assertEqual(len(trace["首次维修回执"]), 1)
        self.assertEqual(len(trace["首次换件"]["换件明细"]), 2)

        # 船只调度按第二张复开调度回执直接「领取回访」给 B3（独立领工路径）。
        claim = self.client.post(f"/api/reopen/claim/{rk2}", json={"船号": "B3"}).json()
        self.assertTrue(claim["ok"], claim)
        self.assertEqual(claim["visit"]["指派船号"], "B3")
        self.assertEqual(claim["visit"]["领工方式"], "调度认领")
        conf = claim["confirmation"]
        self.assertEqual(conf["可签到资格数"], 1)
        only = conf["唯一可签到航次"]
        self.assertTrue(only.startswith("VY-B3-"))
        self.assertEqual(conf["可签到航次"], [only])

        # B3 路径：做完才能归档。
        blocked = self.client.post("/api/reopen/archive", json={"复开号": rk2}).json()
        self.assertFalse(blocked["ok"])
        self.client.post("/api/reopen/sign", json={"复开号": rk2}).json()
        res = self.client.post("/api/reopen/result", json={
            "复开号": rk2, "回访结果": "B3 到场复查 F9，信号稳定，验收合格",
        }).json()
        self.assertTrue(res["ok"], res)
        arc = self.client.post("/api/reopen/archive", json={"复开号": rk2}).json()
        self.assertTrue(arc["ok"], arc)
        self.assertEqual(arc["visit"]["状态"], "已归档")


class GenericActionContractTests(unittest.TestCase):
    """用通用登记接口自建一套 F10/B4 夹具，只走 /api 通用动作与统一命令口。"""

    @classmethod
    def setUpClass(cls):
        cls.client = client

    def _create(self, module: str, values: dict) -> int:
        resp = self.client.post(f"/api/{module}", json={"values": values}).json()
        self.assertTrue(resp["ok"], resp)
        return resp["entry"]["id"]

    def test_generic_actions_and_command_endpoint(self):
        maint_id = self._create("equip_maint", {
            "维修编号": "WX-F10-20261205-09", "设备编号": "F10",
            "设备名称": "监测浮标F10", "安装位置": "F10站位",
            "型号": "FB-1", "维护人员": "机务周工", "状态": "换件交回后掉线",
            "原派修船": "B4",
        })
        ship_id = self._create("ship_schedule", {
            "船名": "海勤B4", "船号": "B4", "船舶编号": "B4",
            "作业类型": "浮标维修", "船长": "测试船长",
            "出航时间": "2026-12-05 08:00", "返航时间": "2026-12-05 11:00",
            "计划返航时间": "2026-12-05 11:00", "实际返航时间": "",
            "当前位置": "F10作业点", "在航状态": "作业中",
            "回访资格": True, "资质齐全": True, "领工状态": "旧航次在作业点",
            "航次号": "VY-B4-20261205-AM",
        })
        # 通用复开动作（无 params，原因走 remark）。
        r = self.client.post(f"/api/equip_maint/{maint_id}/actions",
                             json={"action": "复开", "remark": "验收掉线需回访"}).json()
        self.assertTrue(r["ok"], r)
        rk = r["entry"]["最新复开号"]
        self.assertTrue(rk.startswith("FK-F10-"))

        # 统一命令口 + 通用船只动作「追加领工」。
        cmd = self.client.post("/api/reopen/action", json={
            "action": "追加领工", "复开号": rk, "船号": "B4",
        }).json()
        self.assertTrue(cmd["ok"], cmd)
        self.assertEqual(cmd["confirmation"]["可签到资格数"], 1)

        ship_action = self.client.post(f"/api/ship_schedule/{ship_id}/actions", json={
            "action": "提交真实返航回执", "params": {"复开号": rk, "返航时间": "2026-12-05 17:00"},
        }).json()
        self.assertTrue(ship_action["ok"], ship_action)
        self.assertEqual(ship_action["entry"]["返航时间"], "2026-12-05 11:00")
        self.assertEqual(ship_action["entry"]["实际返航时间"], "2026-12-05 17:00")

        # 旧航次签到被拒；新航次上报并归档。
        sign_old = self.client.post(f"/api/ship_schedule/{ship_id}/actions", json={
            "action": "签到", "params": {"复开号": rk, "航次号": "VY-B4-20261205-AM"},
        }).json()
        self.assertFalse(sign_old["ok"])
        res = self.client.post(f"/api/ship_schedule/{ship_id}/actions", json={
            "action": "提交回访结果", "params": {"复开号": rk, "回访结果": "F10 复测正常"},
        }).json()
        self.assertTrue(res["ok"], res)
        arc = self.client.post(f"/api/ship_schedule/{ship_id}/actions", json={
            "action": "归档回访", "params": {"复开号": rk},
        }).json()
        self.assertTrue(arc["ok"], arc)
        self.assertEqual(arc["entry"]["状态"], "已归档")

    def test_unknown_action_and_missing_ref_are_business_failures(self):
        r = self.client.post("/api/equip_maint/6/actions", json={"action": "不存在的动作"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["ok"])
        bad = self.client.get("/api/reopen/receipts/NO-SUCH-RECEIPT").json()
        self.assertFalse(bad["ok"])
        self.assertIn("不存在", bad["message"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
