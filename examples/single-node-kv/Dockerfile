# The base is the official Kimi Dynamo runtime, also usable as plain vLLM.
# BASE_IMAGE must be resolved to an immutable repository digest by build-image.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG MOONCAKE_VERSION=0.3.14
USER root
RUN python3 -m pip install --no-cache-dir --no-deps "mooncake-transfer-engine==${MOONCAKE_VERSION}"
