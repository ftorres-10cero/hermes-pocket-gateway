FROM python:3.12-slim

RUN useradd --system --uid 10001 gateway && mkdir /data /files && chown gateway /data /files
WORKDIR /app
COPY pyproject.toml .
COPY agentia_gateway agentia_gateway
RUN pip install --no-cache-dir .

USER gateway
VOLUME /data
EXPOSE 8080
CMD ["uvicorn", "agentia_gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
