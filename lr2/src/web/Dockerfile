# Static page of the gallery; nginx runs as a non-root user on port 8080
FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY --chown=nginx:nginx static/ /usr/share/nginx/html/
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/"]
