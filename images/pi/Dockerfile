ARG BASE_IMAGE=vulnharness-base:0.2.0
FROM ${BASE_IMAGE}

ARG PI_VERSION=1.5.2
ENV PI_SKIP_VERSION_CHECK=1 \
    PI_PROGRAM_STATUS=1
RUN npm install -g @earendil-works/pi-coding-agent@${PI_VERSION} \
    && pi --version | grep -F "${PI_VERSION}"

COPY images/runtime /opt/vulnharness/runtime
COPY images/pi/driver.py /opt/vulnharness/driver.py
RUN chmod 0755 /opt/vulnharness/runtime/vulnharness-entry
