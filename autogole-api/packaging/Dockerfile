FROM opensciencegrid/software-base:24-el9-release

# This image intentionally runs as root. The base image starts supervisord as
# root (the deployment invokes it with -u 0), and RTMon writes to /var/log/rtmon,
# /srv and /etc/grid-security at runtime, the last of which is refreshed by
# fetch-crl. Switching to a non-root user requires reworking the supervisord
# setup and the volume ownership in the deployment, so the finding is recorded
# here rather than silently disabled. See also .trivyignore.
#checkov:skip=CKV_DOCKER_3:supervisord runs as root; see the comment above

# python3.12 rather than the EL9 default 3.9: fixed releases of pillow, urllib3
# and numpy need Python >= 3.10, so on 3.9 pip kept installing vulnerable ones.
# hadolint ignore=DL3033
RUN yum -y install wget epel-release && \
    yum -y update && \
    yum -y install git python3.12 python3.12-devel python3.12-pip gcc openssl-devel cronie fetch-crl graphviz && \
    yum clean all

# Create necessary directories
WORKDIR /opt
RUN mkdir -p /opt/icons/ /etc/rtmon/templates/ /var/log/rtmon/ /etc/grid-security/certificates/

# Upgrade pip, setuptools and wheel and install the SENSE Py Client
WORKDIR /opt/sense-o-py-client
# hadolint ignore=DL3013
RUN python3.12 -m pip install --no-cache-dir --upgrade pip setuptools wheel && \
    git clone https://github.com/sdn-sense/sense-o-py-client.git . && \
    python3.12 -m pip install --no-cache-dir -r requirements.txt && python3.12 -m pip install --no-cache-dir .

# Install RTMON
# Source ref to build from. Defaults to master, so an unargumented build is
# exactly the production build; a test image is built with
# --build-arg RTMON_BRANCH=<branch>.
ARG RTMON_BRANCH=master
WORKDIR /opt/sense-rtmon
RUN git clone --branch "${RTMON_BRANCH}" --single-branch https://github.com/esnet/sense-rtmon.git .
WORKDIR /opt/sense-rtmon/autogole-api
# --no-build-isolation: the urllib3-future .pth hook (pulled in by grafana-client)
# breaks pip's isolated build environment; setuptools and wheel are installed above.
# hadolint ignore=DL3013
RUN python3.12 -m pip install --no-cache-dir -r requirements.txt && \
    python3.12 -m pip install --no-cache-dir --no-build-isolation . && \
    python3.12 -m pip install --no-cache-dir --upgrade urllib3 requests chardet && \
    cp src/templates/* /etc/rtmon/templates/ && \
    mkdir -p /opt/rtmon && cp -r src/topology /opt/rtmon/topology

# The compiler and headers were only needed for the pip builds above.
RUN yum -y remove gcc python3.12-devel openssl-devel && yum -y autoremove && yum clean all

# Download CA certificates with a progress bar
WORKDIR /etc/grid-security/certificates/
RUN wget --progress=dot:giga https://raw.githubusercontent.com/sdn-sense/rm-configs/master/CAs/SiteRM.pem -O e52ac827.0

# Copy necessary files
COPY files/etc/supervisord.d/10-server.conf /etc/supervisord.d/10-server.conf
COPY files/etc/supervisord.d/20-http.conf /etc/supervisord.d/20-http.conf
COPY icons/host.png /opt/icons/host.png
COPY icons/switch.png /opt/icons/switch.png
COPY icons/BGP.png /opt/icons/BGP.png
COPY icons/multipoint.png /opt/icons/multipoint.png

WORKDIR /opt
# Get latest CA's while suppressing warnings
RUN fetch-crl || echo "Suppress warnings."

# Report container health from the RTMon heartbeat. Liveness only: an unreachable
# SENSE-O orchestrator is a remote outage that restarting the container cannot
# fix, so that is surfaced through readiness instead. Resolves Trivy DS-0026 and
# the Checkov HEALTHCHECK policy.
HEALTHCHECK --interval=60s --timeout=15s --start-period=180s --retries=3 \
    CMD ["RTMon-Health", "--mode", "liveness"]
