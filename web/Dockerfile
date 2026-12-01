FROM node:22-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
RUN apk add --no-cache openssl
ENV TLS_REDIRECT=0 HTTPS_PORT=443 TLS_HOSTNAME=localhost
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/app.conf /etc/nginx/redline/app.conf
COPY --chmod=755 nginx/05-redline-tls.sh /docker-entrypoint.d/05-redline-tls.sh
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 80 443
