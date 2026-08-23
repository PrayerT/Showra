# syntax=docker/dockerfile:1
# Showra → tanchi API 镜像（Bun / Hono / PostgreSQL raw-SQL）。
# Build context = Showra 仓库根目录（deploy.sh 以 $ROOT 为上下文）。

FROM oven/bun:1.4.0-slim AS deps
WORKDIR /repo
COPY services/tanchi/package.json services/tanchi/bun.lock services/tanchi/bunfig.toml ./
COPY services/tanchi/apps/api/package.json ./apps/api/package.json
COPY services/tanchi/apps/web/package.json ./apps/web/package.json
COPY services/tanchi/packages/shared/package.json ./packages/shared/package.json
RUN bun install --frozen-lockfile --production

FROM oven/bun:1.4.0-slim
ENV NODE_ENV=production
WORKDIR /app
COPY --from=deps /repo/node_modules ./node_modules
COPY services/tanchi/apps/api/package.json services/tanchi/apps/api/tsconfig.json ./
COPY services/tanchi/apps/api/src ./src
COPY services/tanchi/apps/api/scripts ./scripts
COPY services/tanchi/apps/api/migrations ./migrations
COPY services/tanchi/apps/api/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
USER bun
ENV HOME=/home/bun
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD bun -e 'const r = await fetch("http://127.0.0.1:3000/"); process.exit(r.ok ? 0 : 1)'
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["bun", "src/index.ts"]
