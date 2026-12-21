# The web app and the command line in one image. Postgres is not in here: docker-compose.yml runs it beside
# the app, or point LEDGER_DATABASE_URL at any Postgres 16+ (Neon, Supabase, your own).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# The dependencies are the ones pyproject.toml lists (what a host installs), plus the web server.
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install -r /tmp/requirements.txt "uvicorn>=0.30" \
 && rm /tmp/requirements.txt

COPY schema ./schema
COPY ledger ./ledger
COPY docker ./docker

# Never as root.
RUN useradd --system --uid 10001 --home /app ledger && chmod +x docker/entrypoint.sh
USER ledger

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 CMD ["python", "docker/healthcheck.py"]
ENTRYPOINT ["docker/entrypoint.sh"]
