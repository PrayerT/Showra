FROM docker.m.daocloud.io/library/node:22-alpine AS build

WORKDIR /src
COPY . .
RUN npm ci

ARG APP_DIRECTORY
ARG APP_WORKSPACE
RUN test -n "$APP_DIRECTORY" \
    && test -n "$APP_WORKSPACE" \
    && npm run build --workspace "$APP_WORKSPACE" \
    && cp -R "apps/$APP_DIRECTORY/dist" /web-dist

FROM docker.m.daocloud.io/library/nginx:1.28-alpine
COPY infra/images/static-web.nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web-dist/ /usr/share/nginx/html/
# Static files copied from a host checkout can carry restrictive modes (e.g. a
# hand-made favicon.svg at 0600); nginx workers run unprivileged and need 0644.
RUN chmod 644 /usr/share/nginx/html/favicon.svg 2>/dev/null || true
EXPOSE 8080
