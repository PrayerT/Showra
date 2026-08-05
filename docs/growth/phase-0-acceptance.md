# Showra Growth Phase 0 验收记录

验收日期：2026-08-05

## 结论

Phase 0 的工程基线已在本机真实 PostgreSQL、Redis 和 Celery 环境中通过验收，并在首次 GitHub Actions 托管运行中通过全部后端与前端门禁。

当前结论为 **Phase 0 验收通过，允许进入 Phase 1**。基线提交 `3af03e7` 已推送到私有仓库 `PrayerT/Showra` 的 `main` 分支；首次 [Growth CI](https://github.com/PrayerT/Showra/actions/runs/30991989650) 运行成功。

## 环境

| 组件 | 验收版本或配置 |
| --- | --- |
| macOS | 26.6，Apple Silicon `arm64` |
| Docker Client/Server | 29.7.1 |
| Docker Compose | 5.4.0 |
| PostgreSQL | 17 Alpine，数据库 `showra` 与 `showra_growth` 隔离 |
| Redis | 8 Alpine，Growth 使用 DB 1 |
| Python | uv 管理的 CPython 3.12（与 Growth CI 一致） |
| Node.js | 22.17.0 |

## Phase 0 验收项

| 验收项 | 结果 | 验证方式 |
| --- | --- | --- |
| 一条命令启动本地环境 | 通过 | `make growth-dev` |
| PostgreSQL 健康检查 | 通过 | `pg_isready -U showra -d showra_growth` |
| Catalog/Growth 数据库隔离 | 通过 | 同一实例存在独立的 `showra`、`showra_growth` 数据库 |
| Redis 健康检查 | 通过 | `redis-cli ping` 返回 `PONG` |
| Growth API liveness | 通过 | `/api/v1/growth/health/live` 返回 HTTP 200 |
| Growth API readiness | 通过 | `/api/v1/growth/health/ready` 完成真实数据库查询并返回 HTTP 200 |
| Celery Worker | 通过 | `celery inspect ping` 返回 `pong` |
| Growth Web | 通过 | Vite `5174` 返回应用 HTML，并通过 API 代理获取健康状态 |
| 数据库迁移 | 通过 | 初始迁移全部正向应用；`makemigrations --check --dry-run` 无漂移 |
| Django 系统检查 | 通过 | `manage.py check` 无问题 |
| 后端单元/Contract 测试 | 通过 | SQLite 测试配置下 10/10 通过 |
| PostgreSQL 集成测试 | 通过 | `--ds=config.settings` 下 10/10 通过 |
| 后端 lint/format | 通过 | Ruff 检查通过，42 个 Python 文件格式合规 |
| Growth Web 类型检查 | 通过 | TypeScript project build 通过 |
| Growth Web 测试 | 通过 | Vitest 1/1 通过 |
| Growth Web 生产构建 | 通过 | Vite build 通过 |
| 本地 CI 等价门禁 | 通过 | `make growth-check` |
| GitHub Actions | 通过 | 首次 Growth CI：backend、web 全部成功（run `30991989650`） |

## 可复现命令

```bash
# 启动并持续运行完整 Growth 本地环境
make growth-dev

# 在另一个终端复查运行态
make growth-smoke

# 执行与 Growth CI 对齐的质量门禁
make growth-check

# 强制使用真实 PostgreSQL 创建临时测试库执行测试
uv run --project services/growth_api pytest \
  services/growth_api/tests --ds=config.settings
```

停止 `make growth-dev` 后，API、Worker 和 Web 会退出，PostgreSQL 与 Redis 保持运行；需要停止基础设施时执行：

```bash
make infra-down
```

## Phase 1 准入结果

1. 已建立并检查首次 Git 基线提交 `3af03e7`。
2. 已配置 Git remote，并将 `main` 推送到私有仓库 `PrayerT/Showra`。
3. `.github/workflows/growth-ci.yml` 首次托管运行全部绿色。
4. 已更新根目录与 Growth 子项目 `AGENTS.md`，将允许范围切换到 Phase 1。

> 2026-08-05 方向更新：Phase 0 工程验收结论保持不变；后续业务阶段已正式重构为 Portfolio Autopilot Slice 0～7。产品根为 `GrowthMandate + Portfolio Autopilot`，实验可转正为 GrowthProgram；不再执行本记录原先建议的 Evidence/Claim 首切片。
