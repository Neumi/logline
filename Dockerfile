# Logline in a container. Built by .github/workflows/release.yml from the release's wheel
# (dist/); locally: python -m build && docker build -t logline .
#
#   docker run -p 5051:5051 ghcr.io/neumi/logline                 a simulated boat
#   docker run -p 5051:5051 -v logline:/logline \
#     -e LOGLINE_CONFIG=/logline/logline.toml --device /dev/ttyUSB0 ghcr.io/neumi/logline
#
# /logline holds the setup (made by `logline init` on the first start) and all data.
FROM python:3.13-slim

COPY dist/*.whl /tmp/
RUN pip install --no-cache-dir "$(ls /tmp/*.whl)[serial]" && rm /tmp/*.whl

ENV LOGLINE_CONFIG=/logline/simulator.toml
VOLUME /logline
EXPOSE 5051
CMD ["sh", "-c", "[ -f /logline/simulator.toml ] || logline init /logline; exec logline run --host 0.0.0.0"]
