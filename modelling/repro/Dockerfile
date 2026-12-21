# syntax=docker/dockerfile:1
#
# Reproducible runtime for the five-fold OOF rebuild (PORT-11 prerequisite).
#
# This image is deliberately separate from `docker/modelling/Dockerfile` so the rebuild has its
# own immutable identity: it contains only the `modelling/repro` package, and its dependency set
# is the same 12 approved pins with the same linux/arm64 hashes. Nothing about the historical
# modelling runtime, the Compose services or the database is touched.
#
# Base image pinned by tag *and* digest: python:3.12.3-slim-bookworm, arm64/linux,
# sha256:afc139a0a640942491ec481ad8dda10f2c5b753f5c969393b12480155fe15a63.

FROM python:3.12.3-slim-bookworm@sha256:afc139a0a640942491ec481ad8dda10f2c5b753f5c969393b12480155fe15a63

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    TMPDIR=/tmp/repro \
    PYTHONPATH=/app/repro \
    # Single-threaded numerical libraries: determinism, and the memory envelope.
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1

RUN groupadd --system --gid 10001 modeller \
 && useradd --system --uid 10001 --gid modeller --create-home --home-dir /home/modeller \
            --shell /usr/sbin/nologin modeller \
 && mkdir -p /app/repro /tmp/repro \
 && chown -R modeller:modeller /app /tmp/repro

COPY modelling/repro/requirements.lock /tmp/requirements.lock

# Hash-verified install plus a version assertion: a silent upgrade fails the build.
RUN python -m pip install --require-hashes --no-cache-dir -r /tmp/requirements.lock \
 && python -m pip check \
 && python -c "import importlib.metadata as m, re, sys; \
pins=re.findall(r'^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)', open('/tmp/requirements.lock').read(), re.M); \
bad=[n+'=='+v for n,v in pins if m.version(n) != v]; \
print('MISMATCH: ' + ', '.join(bad) if bad else 'installed versions match the %d approved pins' % len(pins)); \
sys.exit(1 if bad or len(pins) != 12 else 0)" \
 && rm -f /tmp/requirements.lock

COPY --chown=modeller:modeller modelling/repro/ /app/repro/

USER modeller
WORKDIR /app/repro

# One-shot by design: no server, no port, no database client configured.
ENTRYPOINT ["python"]
CMD ["--version"]
