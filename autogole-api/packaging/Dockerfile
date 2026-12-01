FROM opensciencegrid/software-base:24-el9-release

# This image intentionally runs as root. The base image starts supervisord as
# root (the deployment invokes it with -u 0), and RTMon writes to /var/log/rtmon,
# /srv and /etc/grid-security at runtime, the last of which is refreshed by
# fetch-crl. Switching to a non-root user requires reworking the supervisord
# setup and the volume ownership in the deployment, so the finding is recorded
# here rather than silently disabled. See also .trivyignore.
#checkov:skip=CKV_DOCKER_3:supervisord runs as root; see the comment above

# hadolint ignore=DL3033
RUN yum -y install wget epel-release && \
    yum -y install git python3 python3-pyyaml python3-devel python3-pip gcc openssl-devel cronie python3-pyOpenSSL fetch-crl graphviz && \
    yum clean all

# Create necessary directories
WORKDIR /opt
RUN mkdir -p /opt/icons/ /etc/rtmon/templates/ /var/log/rtmon/ /etc/grid-security/certificates/

# Upgrade PIP SetupTools and wheek and Install SENSE Py Client
WORKDIR /opt/sense-o-py-client
RUN pip3 install --no-cache-dir --upgrade setuptools==58.2.0 wheel==0.37.0 && \
    git clone https://github.com/sdn-sense/sense-o-py-client.git . && \
    pip3 install --no-cache-dir -r requirements.txt && pip3 install --no-cache-dir .

# Install RTMON
# Source ref to build from. Defaults to master, so an unargumented build is
# exactly the production build; a test image is built with
# --build-arg RTMON_BRANCH=<branch>.
ARG RTMON_BRANCH=master
WORKDIR /opt/sense-rtmon
RUN git clone --branch "${RTMON_BRANCH}" --single-branch https://github.com/esnet/sense-rtmon.git .
WORKDIR /opt/sense-rtmon/autogole-api
# hadolint ignore=DL3013
RUN pip3 install --no-cache-dir -r requirements.txt && \
    pip3 install --no-cache-dir . && \
    pip3 install --no-cache-dir --upgrade urllib3 requests chardet && \
    cp src/templates/* /etc/rtmon/templates/ && \
    mkdir -p /opt/rtmon && cp -r src/topology /opt/rtmon/topology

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
