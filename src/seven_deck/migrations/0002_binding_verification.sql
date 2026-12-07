-- 0002_binding_verification.sql — 统一账号映射的验证状态与来源（decisions/0091）
--
-- 只加列、不删列、不改旧列语义；0001 的旧行默认可读。
-- `remote_id` 与 `token_user_id` 仍是两个物理列（读进度 / 换票各用一份），
-- 一致性由写入路径与账号中心检查保证，不在迁移里猜历史数据。

ALTER TABLE bindings ADD COLUMN verify_state TEXT NOT NULL DEFAULT '';
ALTER TABLE bindings ADD COLUMN last_verified_at TEXT NOT NULL DEFAULT '';
ALTER TABLE bindings ADD COLUMN last_used_at TEXT NOT NULL DEFAULT '';
ALTER TABLE bindings ADD COLUMN source TEXT NOT NULL DEFAULT 'legacy';

-- 健康探测要区分 down / timeout；旧缓存行 status='' 按 up 布尔回退。
ALTER TABLE probe_cache ADD COLUMN status TEXT NOT NULL DEFAULT '';
