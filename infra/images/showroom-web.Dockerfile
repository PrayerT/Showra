FROM docker.m.daocloud.io/library/node:22-alpine AS build

WORKDIR /src
COPY . .
RUN npm ci

ARG NEXT_PUBLIC_API_BASE_URL=/api/v1
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
RUN npm run build --workspace @showra/showroom-web

FROM docker.m.daocloud.io/library/node:22-alpine

ENV NODE_ENV=production \
    HOSTNAME=0.0.0.0 \
    PORT=3000
WORKDIR /app

RUN addgroup -S -g 10003 showra-web \
    && adduser -S -u 10003 -G showra-web showra-web

COPY --from=build --chown=showra-web:showra-web /src/apps/showroom_web/.next/standalone ./
COPY --from=build --chown=showra-web:showra-web /src/apps/showroom_web/.next/static ./apps/showroom_web/.next/static
# Next.js `output: "standalone"` does not bundle `public/`; copy it so static
# assets under /brand and /landing are actually served instead of falling
# through to the HTML app shell.
COPY --from=build --chown=showra-web:showra-web /src/apps/showroom_web/public ./apps/showroom_web/public

USER showra-web
EXPOSE 3000
CMD ["node", "apps/showroom_web/server.js"]
