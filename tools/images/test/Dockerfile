# syntax=docker/dockerfile:1.7
# The firmware's shell for the tests of the router scripts. BusyBox is built
# with the applets and limits of the ASUSWRT-Merlin 3004 and 3006 firmware:
# 32-bit shell arithmetic, no "command", no $RANDOM, and none of od, stat,
# timeout, setsid, mkfifo, mktemp and sha256sum, which some models lack.
FROM python:3.12-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS busybox
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends gcc make libc6-dev bzip2 >/dev/null
ADD --checksum=sha256:27667e0f2328fdbd79cfd622e4453e5c57e58f781c5da97c9be337d93aa2a02e https://busybox.net/downloads/busybox-1.25.1.tar.bz2 /src/
WORKDIR /src
COPY busybox.sh /src/
RUN sh busybox.sh

FROM python:3.12-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS router
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl >/dev/null && rm -rf /var/lib/apt/lists/*
COPY --from=busybox /opt/busybox /opt/busybox
# The scripts name /bin/sh, and that is BusyBox on the router.
RUN ln -sf /opt/busybox/busybox /bin/sh
LABEL org.opencontainers.image.source=https://github.com/thetapilla/airbox-koolshare \
      org.opencontainers.image.description="The firmware's shell for the tests of Airbox"
