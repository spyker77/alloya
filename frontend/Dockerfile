FROM node:26.12.0-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./

RUN npm ci

COPY . .

ARG VITE_API_URL=""
ARG PUBLIC_BASE_URL=https://alloya.ru
ARG APP_VERSION=0.0.0-dev

RUN npm run build

FROM node:26.12.0-alpine AS runner

WORKDIR /app

ENV NODE_ENV=production

COPY --from=builder --chown=node:node /app/build ./build
COPY --from=builder --chown=node:node /app/package.json /app/package-lock.json ./

RUN apk upgrade --no-cache \
    && npm ci --omit=dev \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx \
    && chown -R node:node /app

USER node

EXPOSE 3000

CMD ["node", "build"]
