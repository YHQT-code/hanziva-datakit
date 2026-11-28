FROM node:22-bookworm-slim AS web
WORKDIR /app/apps/web
COPY apps/web/package*.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm AS build
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
COPY --from=web /app/src/datakit/web src/datakit/web
RUN pip wheel --wheel-dir /wheels .

FROM python:3.12-slim-bookworm
RUN groupadd --gid 10001 datakit && useradd --uid 10001 --gid 10001 --create-home datakit
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels hanziva-datakit && rm -rf /wheels \
    && install -d -o datakit -g datakit /home/datakit/data
USER datakit
ENV XDG_DATA_HOME=/home/datakit/data
VOLUME ["/home/datakit/data"]
EXPOSE 18765
CMD ["uvicorn", "datakit.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "18765", "--no-proxy-headers"]
