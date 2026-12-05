FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
FROM base AS bootstrap
COPY docker/init_credentials.py /usr/local/bin/gatehouse-init-credentials
CMD ["python", "/usr/local/bin/gatehouse-init-credentials"]

FROM base AS app
WORKDIR /srv/gatehouse
COPY requirements.lock .
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.lock
RUN groupadd --gid 10001 gatehouse && useradd --uid 10001 --gid gatehouse --no-create-home gatehouse
COPY gatehouse ./gatehouse
RUN chmod -R a+rX ./gatehouse
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "gatehouse.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--no-server-header", "--no-access-log"]

FROM app AS tests
USER root
COPY requirements-test.lock .
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.lock -r requirements-test.lock
COPY pyproject.toml .
COPY tests ./tests
RUN chmod a+r pyproject.toml && chmod -R a+rX ./tests
USER 10001:10001
CMD ["python", "-m", "pytest"]

FROM postgres:16.16-alpine3.23@sha256:9cd3f3bf488bc5b8baa92709d87b7dfd903e6f479bddc87052ffc34adcedfa06 AS database
COPY docker/init_app_role.sh /docker-entrypoint-initdb.d/10-gatehouse-app-role.sh
RUN chmod 0755 /docker-entrypoint-initdb.d/10-gatehouse-app-role.sh
