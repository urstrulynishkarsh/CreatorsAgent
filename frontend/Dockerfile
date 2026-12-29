# Build the static files with Node, then serve them with nginx.
FROM node:24-alpine AS build
WORKDIR /app

# Installed before the code is copied so code changes reuse this cached layer.
COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM nginx:stable-alpine
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
