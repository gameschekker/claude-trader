# Offizielles Community-Image (amd64 + arm64/Raspberry Pi), IB Gateway + IBC
FROM ghcr.io/gnzsnz/ib-gateway:stable
USER root
RUN apt-get update && apt-get install -y --no-install-recommends jq util-linux \
    && rm -rf /var/lib/apt/lists/*
COPY ha-run.sh /ha-run.sh
RUN chmod +x /ha-run.sh
CMD ["/ha-run.sh"]
