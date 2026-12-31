ARG BASE_IMAGE=docker:27-cli
FROM ${BASE_IMAGE}

COPY scripts/auto_update_official_cpa.sh /usr/local/bin/auto_update_official_cpa.sh
RUN apk add --no-cache flock && command -v flock \
    && chmod 0755 /usr/local/bin/auto_update_official_cpa.sh

ENTRYPOINT ["/bin/sh", "/usr/local/bin/auto_update_official_cpa.sh"]
