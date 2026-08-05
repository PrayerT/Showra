# Showra Growth API

Growth API 是 Monorepo 内独立运行的 Django 服务。它不导入 Catalog API 的领域模块，也不访问 Catalog 数据库。

## 本地运行

```bash
make growth-dev
```

默认地址：`http://localhost:8001/api/v1/growth/health/live`。

## 验证

```bash
make growth-smoke
make growth-check
```

当前只包含 Phase 0 的组织、成员关系、RBAC、审计事件、健康检查和错误基础设施。
