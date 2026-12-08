FROM node:20-bullseye as build

WORKDIR /app

# Increase Node.js memory limit
ENV NODE_OPTIONS="--max-old-space-size=4096"

# Install dependencies first (better layer caching)
COPY package*.json ./
RUN npm install
COPY . .

# Vite bakes VITE_* env vars into the bundle at build time, so Sentry config comes in as build args
ARG VITE_SENTRY_DSN
ARG VITE_SENTRY_RELEASE

# The Sentry auth token (source map upload) is a BuildKit secret so it isn't kept in the image or its history.
# Without it (local builds) the upload is skipped
RUN --mount=type=secret,id=sentry_auth_token \
    SENTRY_AUTH_TOKEN="$(cat /run/secrets/sentry_auth_token 2>/dev/null)" npm run build

FROM nginx:alpine

WORKDIR /usr/share/nginx/html

# Set default port
ENV PORT=80

# Copy built files and nginx config
COPY --from=build /app/dist .
COPY nginx.conf /etc/nginx/conf.d/default.conf

# Copy SVG and PNG assets to stable locations to bypass Vite hashing for OG metadata and predictable URLs
RUN mkdir -p assets/images
COPY --from=build /app/assets/images/*.png ./assets/images/

# Set proper permissions for nginx config
RUN chown nginx:nginx /etc/nginx/conf.d/default.conf \
    && chmod 644 /etc/nginx/conf.d/default.conf

EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
