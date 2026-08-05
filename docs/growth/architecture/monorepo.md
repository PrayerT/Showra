# Showra Growth Monorepo 架构

## 部署边界

```text
Catalog clients -> Catalog API (services/api) -> showra database
                         |
                         | Product Fact API v1
                         v
Growth Web ------> Growth API (services/growth_api) -> showra_growth database
```

Catalog 和 Growth 可以使用同一个 PostgreSQL 服务与 Redis 服务，但数据库、迁移历史、Celery 命名空间和运行端口独立。

| 单元 | 本地端口 | 数据 |
| --- | ---: | --- |
| Catalog API | 8000 | PostgreSQL `showra`、Redis DB 0 |
| Growth API | 8001 | PostgreSQL `showra_growth`、Redis DB 1 |
| Catalog Admin | 5173 | Catalog API |
| Growth Web | 5174 | Growth API |
| Showroom | 3000 | Catalog API |

## 允许共享

- `packages/contracts` 中的版本化传输对象和 JSON Schema；
- `packages/ui` 中不包含业务状态的表现组件；
- 根级 Node 工具链、Makefile、CI 和 Docker 网络；
- 身份协议与组织标识格式。

## 禁止共享

- Django ORM 模型、Repository、数据库表和内部状态机；
- 未版本化的 Python 或 TypeScript 领域对象；
- Catalog 的 AI 生成文案作为 Growth 事实证据；
- 通过共享数据库绕过 Product Fact API。

## 本地联调

Catalog 发布 Product Fact Snapshot，Growth 使用版本化契约导入。接口变更应先修改共享 Schema 和 Contract 测试，再分别修改生产者与消费者。
