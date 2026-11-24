FROM node:20-slim AS build
WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
# .template + the templates/ dir: the official image's entrypoint runs
# envsubst over every env var currently set in the container against
# this file, writing the result to conf.d/default.conf at startup --
# see docker-compose.yml's AUTH_DOMAIN. Keeps the real auth domain out
# of this (checked-into-git) file entirely.
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
EXPOSE 80
