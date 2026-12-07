# Agent factory in one container: Claude Code, gh, git and Python 3.11, stdlib only. The container is also the
# sandbox for headless workers: they see only what is mounted here. Build from the repo root:
#   docker compose -f docker/compose.yml build
FROM node:22-bookworm-slim

ARG CLAUDE_CODE_VERSION=latest
# Extra Debian packages. Not needed for JDK, Node or Maven: `factory toolchain` installs those per repo at setup.
ARG EXTRA_APT=""

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates curl git gnupg jq less openssh-client procps \
        python3 ripgrep tzdata \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli.gpg \
 && curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
 && arch=$(dpkg --print-architecture) \
 && echo "deb [arch=$arch signed-by=/etc/apt/keyrings/githubcli.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
 && echo "deb [arch=$arch signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian bookworm stable" \
        > /etc/apt/sources.list.d/docker.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends gh docker-ce-cli $EXTRA_APT \
 && rm -rf /var/lib/apt/lists/*

# CA bundle the entrypoint builds at every start: the system CAs plus docker/certs/*.crt (a corporate proxy's CA).
ENV FACTORY_CA_BUNDLE=/home/node/.cache/factory/ca-bundle.crt
ENV SSL_CERT_FILE=$FACTORY_CA_BUNDLE NODE_EXTRA_CA_CERTS=$FACTORY_CA_BUNDLE GIT_SSL_CAINFO=$FACTORY_CA_BUNDLE \
    CURL_CA_BUNDLE=$FACTORY_CA_BUNDLE

# Global npm install: Claude Code cannot update itself as the node user. Rebuild the image to update.
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" && npm cache clean --force
ENV DISABLE_AUTOUPDATER=1

# A pristine copy of the factory (with its git history). The entrypoint clones it into the work volume on first start;
# later `git pull /opt/agent-factory` takes a newer image's code without network access.
COPY --chown=node:node . /opt/agent-factory
RUN git config --system --add safe.directory /opt/agent-factory

COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/factory-entrypoint
RUN install -d -o node -g node /work /work/agent-factory
USER node
WORKDIR /work
ENTRYPOINT ["factory-entrypoint"]
CMD ["sleep", "infinity"]
