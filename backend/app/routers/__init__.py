"""业务路由汇总：所有模块共用一套资源路由，外加跨模块API路由与复开回访调度路由。"""
from __future__ import annotations

from app.routers import resource
from app.routers import cross_module
from app.routers import reopen

# 复开调度路由放在最前：它在同一 router 内挂载 /api/reopen/* 与
# /api/equip_maint/{id}/reopen 别名，先注册可保证专用接口优先匹配。
ROUTERS = [reopen, resource, cross_module]

# Export resource router for backward compatibility
router = resource.router
