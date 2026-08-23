# syntax=docker/dockerfile:1
# Showra → tanchi Web 镜像（React + Vite SPA，Bun 构建，nginx 静态托管）。
# Build context = Showra 仓库根目录。

FROM oven/bun:1.4.0 AS build
WORKDIR /repo
COPY services/tanchi/package.json services/tanchi/bun.lock ./
COPY services/tanchi/apps/web/package.json ./apps/web/package.json
COPY services/tanchi/apps/api/package.json ./apps/api/package.json
COPY services/tanchi/packages/shared/package.json ./packages/shared/package.json
RUN bun install --frozen-lockfile --filter '@app/web'

COPY services/tanchi/packages ./packages
COPY services/tanchi/apps/web ./apps/web
ARG VITE_API_URL
ENV VITE_API_URL=${VITE_API_URL}
WORKDIR /repo/apps/web
RUN bun run build

FROM nginx:1.27-alpine
COPY services/tanchi/apps/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /repo/apps/web/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -q --spider http://127.0.0.1/health || exit 1
CMD ["nginx", "-g", "daemon off;"]
