## @file  Dockerfile
## @brief Docker image with gcc-m68k-linux-gnu for building and testing xemviewdata.library
##
## Build the Docker image once:
##   docker build -f tools/Dockerfile -t xemviewdata-builder .
##
## From the XemViewData repository root, make the library:
##   docker run --rm -v "$(pwd):/work" xemviewdata-builder
##
## Run the tests on the host and in a 68000 emulator:
##   docker run --rm -v "$(pwd):/work" xemviewdata-builder make test check
##
## @author Bruno FREDERIC
## @date 2026

FROM ubuntu:26.04

# Prevents interactive prompts during build without persisting into the final container.
ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get install --yes --no-install-recommends \
        binutils-m68k-linux-gnu \
        gcc \
        gcc-m68k-linux-gnu \
        make \
        python3 \
        python3-dev \
        python3-venv && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Install dependencies for the emulator tests
RUN python3 -m venv /opt/xemviewdata-venv && \
    /opt/xemviewdata-venv/bin/python -m pip install --no-cache-dir amitools machine68k

ENV PATH="/opt/xemviewdata-venv/bin:${PATH}"
WORKDIR /work
CMD ["make"]