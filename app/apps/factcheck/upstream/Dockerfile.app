# Evidence Desk API (Node). Build context: ./evidence-desk
FROM node:22-bookworm-slim AS deps
# better-sqlite3 falls back to compiling when no prebuilt binary matches
RUN apt-get update && apt-get install -y --no-install-recommends python3 make g++ && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
COPY backend/package*.json ./
RUN npm ci --omit=dev

FROM node:22-bookworm-slim
WORKDIR /app
COPY --from=deps /app/backend/node_modules backend/node_modules
COPY backend backend
# /app/data holds the SQLite files (catalog, labels, chat checks); mount a volume here. Owned by the runtime user so a fresh volume is writable.
RUN mkdir -p /app/data && chown -R 1001:1001 /app/data
ENV HOME=/home/app NODE_ENV=production EDUI_HOST=0.0.0.0 EDUI_PORT=8767
USER 1001:1001
EXPOSE 8767
CMD ["node", "backend/src/server.js"]
