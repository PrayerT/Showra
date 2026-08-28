FROM docker.m.daocloud.io/library/nginx:1.28-alpine

ARG BUILD_DIRECTORY=apps/mobile_flutter/build/web
COPY ${BUILD_DIRECTORY}/ /usr/share/nginx/html/
COPY infra/images/static-web.nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 8080
