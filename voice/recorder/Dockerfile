FROM node:22-slim
RUN mkdir -p /voice && chown node:node /voice
WORKDIR /srv
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY *.mjs ./
USER node
CMD ["node", "index.mjs"]
