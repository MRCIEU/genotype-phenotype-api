FROM python:3.12

WORKDIR /workspace

RUN apt-get update -y && \
    apt-get install -y --no-install-recommends curl git less && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt /tmp/pip-tmp/

RUN pip --disable-pip-version-check --no-cache-dir install -r /tmp/pip-tmp/requirements.txt \
    && rm -rf /tmp/pip-tmp

ENV OPENAPI_URL=/openapi.json

# Reported by /v1/info/version, so the exact image serving a response can be found
ARG GIT_SHA=""
ENV GIT_SHA=$GIT_SHA

COPY app /workspace/app
COPY tests /workspace/tests

ENV OPENAPI_URL=/openapi.json
ENV DOCS_URL=/docs
ENV REDOC_URL=/redoc

ARG USERNAME=opc
ARG USER_UID=1000
ARG USER_GID=$USER_UID
RUN groupadd --gid $USER_GID $USERNAME \
    && useradd --uid $USER_UID --gid $USER_GID -m $USERNAME
USER $USERNAME

EXPOSE 8000
# Set the default shell to bash instead of sh
ENV SHELL /bin/bash
