FROM node:22-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
# Runs as the unprivileged nginx user (uid 101) on 8080/8443: no root, no capabilities. The entry point renders the
# config into conf.d and the TLS hook writes /etc/nginx/tls, so those (and the cache) belong to nginx.
RUN apk add --no-cache openssl \
 && sed -i -e '/^user /d' -e 's,^pid .*,pid /tmp/nginx.pid;,' /etc/nginx/nginx.conf \
 && mkdir -p /etc/nginx/tls \
 && chown -R nginx:nginx /var/cache/nginx /etc/nginx/conf.d /etc/nginx/tls
ENV TLS_REDIRECT=0 HTTPS_PORT=443 TLS_HOSTNAME=localhost \
    API_UPSTREAM=api:8000 KEYCLOAK_UPSTREAM=keycloak:8080 NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/app.conf /etc/nginx/redline/app.conf
COPY --chmod=755 nginx/05-redline-tls.sh /docker-entrypoint.d/05-redline-tls.sh
COPY --from=build /web/dist /usr/share/nginx/html
USER nginx
EXPOSE 8080 8443
