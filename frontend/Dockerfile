FROM node:24.14.1-alpine AS builder

WORKDIR /app

ARG VITE_API_URL=""
ENV VITE_API_URL=$VITE_API_URL

COPY package.json package-lock.json ./

RUN npm ci

COPY . .

RUN npm run build

FROM node:24.14.1-alpine AS runner

WORKDIR /app

ENV NODE_ENV=production

RUN apk add --no-cache wget

COPY --from=builder --chown=node:node /app/build ./build
COPY --from=builder --chown=node:node /app/package.json /app/package-lock.json ./

RUN npm ci --omit=dev && chown -R node:node /app

USER node

EXPOSE 3000

CMD ["node", "build"]
