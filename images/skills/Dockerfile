# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
ARG NODE_IMAGE=docker.io/library/node:26-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33

FROM ${NODE_IMAGE} AS skills
RUN apk add --no-cache git jq zip
COPY images/skills/fetch.sh images/skills/catalog.json /build/
RUN sh /build/fetch.sh /build/catalog.json /out

FROM ${NODE_IMAGE}
WORKDIR /app
COPY images/skills/package.json images/skills/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force
COPY images/skills/server.js ./
COPY --from=skills /out /srv
COPY images/skills/catalog.json /srv/
RUN chmod -R a+rX /srv && node server.js --check
USER node
EXPOSE 8080
CMD ["node", "server.js"]
