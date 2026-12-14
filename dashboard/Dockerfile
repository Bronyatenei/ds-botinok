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
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
    /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
COPY --from=build /app/package.json /app/
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/dist ./dist
COPY --from=build /app/server ./server
COPY --from=build /app/index.html ./index.html
USER 10001
EXPOSE 3000
CMD ["server/index.js"]
