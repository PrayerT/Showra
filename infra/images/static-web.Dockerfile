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
EXPOSE 8080
