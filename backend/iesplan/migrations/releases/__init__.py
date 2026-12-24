"""按公开版本段组织的向前迁移模块集合。

开发规则（方案 A · 单版本段收口）：
1. 日常开发中，凡涉及表结构、约束或持久化 JSON/YAML 契约变化的 PR，直接向
   ``releases/next_release.py`` 追加幂等步骤，不提前绑定未来版本号；
2. 迁移脚本严禁导入会随未来版本演进的业务 ORM 模型（如 ``Project`` / ``Draft``），
   统一采用原生 SQL + 纯 JSON 操作，确保跨多版链式升级（如 ``2.0.0 -> 2.1.0 -> 2.2.0``）安全；
3. 严禁改写不可变历史证据（``project_versions`` / ``calc_snapshots`` /
   ``evidence_packages`` / ``result_index``）；
4. 发版冻结前集中汇总审视 ``next_release.py``，将其冻结为 ``releases/vX_Y_Z.py`` 并登记入
   ``registry.FROZEN_RELEASE_MIGRATIONS``，随后将 ``next_release.py`` 重置为空模板。
"""
