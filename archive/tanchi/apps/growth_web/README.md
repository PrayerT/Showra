# Showra Growth Web

Growth Web 是独立 React + Vite 应用。Phase 0 只提供应用壳层、API 健康状态和架构边界说明。

```bash
make growth-dev
```

默认地址：`http://localhost:5174`，开发代理将 `/api` 转发至 Growth API `8001`。

如果后端、Worker 和基础设施已经独立启动，也可以只运行 `make web-dev-growth`。
