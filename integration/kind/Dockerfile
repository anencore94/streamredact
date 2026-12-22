FROM python:3.12-slim
COPY *.whl /wheel/
RUN set -eu; for wheel in /wheel/*.whl; do pip install --no-cache-dir "$wheel[gateway]"; done
USER 65532
