FROM node:22-alpine AS build
WORKDIR /app
COPY package.json pnpm-workspace.yaml ./
RUN corepack enable && corepack pnpm@10.15.0 install --frozen-lockfile=false
COPY . .
RUN corepack pnpm@10.15.0 build
RUN corepack pnpm@10.15.0 prune --prod

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production
COPY --from=build /app/package.json /app/
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/dist ./dist
COPY --from=build /app/server ./server
COPY --from=build /app/index.html ./index.html
USER node
EXPOSE 3000
CMD ["node", "server/index.js"]
