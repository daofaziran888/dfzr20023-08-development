"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class _Tx:
    """一次跨模块事务的内存快照：对 ``data`` 中列表的修改在提交时整体写回。"""

    __slots__ = ("db", "data")

    def __init__(self, db: sqlite3.Connection, data: dict[str, list]):
        self.db = db
        self.data = data


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        self.tx_active = ContextVar("workbench_multi_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def transaction(self, modules):
        """跨模块写事务：一次性快照多个模块，提交时全部 upsert，失败整体回滚。

        复开回访链路同时改 ``reopen_flow``、``equip_maint``、``ship_schedule``，
        必须在同一个 ``BEGIN IMMEDIATE`` 事务里完成，避免重试产生半截单据。
        """
        module_keys = list(dict.fromkeys(modules))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            data = {module: self.read(db, module) for module in module_keys}
            tx = _Tx(db, data)
            token = self.tx_active.set(tx)
            try:
                yield tx
                for module, records in data.items():
                    db.execute(
                        "INSERT INTO modules(name, records) VALUES(?, ?) "
                        "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                        (module, json.dumps(records, ensure_ascii=False)),
                    )
            finally:
                self.tx_active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        tx = self.tx_active.get()
        if tx is not None:
            if module in tx.data:
                return tx.data[module]
            return self.read(tx.db, module)
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
