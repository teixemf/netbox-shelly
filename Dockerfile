FROM python:3.12-slim-bookworm
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/netbox/venv/bin:$PATH" \
    PYTHONPATH="/opt/netbox/netbox:/etc/netbox-shelly" \
    NETBOX_CONFIGURATION=plugins
WORKDIR /opt/netbox/netbox
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then \
        export CURL_CA_BUNDLE=/run/secrets/build_ca PIP_CERT=/run/secrets/build_ca; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/* \
    && curl --fail --silent --show-error --location --retry 3 \
        https://codeload.github.com/netbox-community/netbox/tar.gz/refs/tags/v4.7.8 \
       | tar -xz --strip-components=1 -C /opt/netbox \
    && python -m venv /opt/netbox/venv \
    && sed 's/psycopg\[c,pool\]/psycopg[binary,pool]/' /opt/netbox/requirements.txt > /tmp/netbox-requirements.txt \
    && /opt/netbox/venv/bin/pip install --no-cache-dir -r /tmp/netbox-requirements.txt netboxlabs-netbox-branching==1.2.5 \
    && useradd --system --no-create-home --uid 999 --gid 0 netbox \
    && mkdir -p static media scripts reports project-static/docs /var/lib/netbox-shelly \
    && chown netbox:root static media scripts reports /var/lib/netbox-shelly

COPY . /opt/netbox-shelly
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi \
    && pip install --no-cache-dir -e /opt/netbox-shelly
USER netbox:root
