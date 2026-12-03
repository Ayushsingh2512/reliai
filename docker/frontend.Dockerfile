FROM node:22-alpine AS source

WORKDIR /app

COPY frontend/package*.json ./
RUN npm ci

COPY frontend/index.html frontend/tsconfig*.json frontend/vite.config.ts ./
COPY frontend/src ./src
COPY frontend/public ./public

FROM source AS verification
RUN npm run build
CMD ["node", "node_modules/vite/bin/vite.js", "preview", "--config", "vite.config.ts", "--host", "0.0.0.0", "--port", "5173", "--strictPort"]

FROM source AS development
CMD ["npm", "run", "dev", "--", "--host"]
