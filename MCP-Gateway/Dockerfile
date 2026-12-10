# MCP Gateway: one authenticated MCP endpoint in front of local (stdio) and
# remote (HTTP/SSE) MCP servers, built on agentgateway.
#
# The agentgateway binary comes from the official multi-arch image (glibc,
# built on Debian trixie), hence a trixie base below. That base is the
# official Node.js 24 image: Debian's own nodejs (20) is too old for many
# recent MCP servers. Bump versions here and in CHANGELOG.md together.
ARG AGENTGATEWAY_VERSION=v1.8.1
FROM ghcr.io/agentgateway/agentgateway:${AGENTGATEWAY_VERSION} AS agentgateway

FROM node:24-trixie-slim

ARG BUILD_VERSION
ARG BUILD_ARCH
ARG UV_VERSION=0.13.14

LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.arch="aarch64|amd64"

# python3 runs the config generator; uv/uvx and node/npx launch most local
# MCP servers; git lets uvx/npx install servers straight from a repository.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        python3 \
        python3-pip \
    && pip install --break-system-packages --no-cache-dir "uv==${UV_VERSION}" \
    && rm -rf /var/lib/apt/lists/* /root/.cache

COPY --from=agentgateway /app/agentgateway /usr/local/bin/agentgateway
RUN agentgateway --version

ENV MCPGW_VERSION="${BUILD_VERSION}"

COPY gateway/ /opt/mcp-gateway/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

EXPOSE 8780

CMD [ "/run.sh" ]
