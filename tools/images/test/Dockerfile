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

# A router to send real traffic through, for tools/smoke_net.py: the same
# shell with the firmware's version of iptables.
FROM python:3.12-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36 AS iptables
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends gcc make libc6-dev bzip2 >/dev/null
ADD --checksum=sha256:867c144e60075e7bebe6fcecf0b65169d5e2d1fa5ceec2ebd9780cd5026123ea https://www.netfilter.org/projects/iptables/files/iptables-1.4.15.tar.bz2 /src/
WORKDIR /src
RUN tar -xjf iptables-1.4.15.tar.bz2 && cd iptables-1.4.15 \
    && ./configure --prefix=/opt/iptables --disable-ipq --disable-devel CFLAGS="-O1 -w -fcommon -D_GNU_SOURCE" >/dev/null \
    && make -j"$(nproc)" >/dev/null 2>&1 && make install >/dev/null 2>&1 && /opt/iptables/sbin/iptables --version

FROM router AS lab
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends iproute2 dnsmasq-base bind9-dnsutils >/dev/null && rm -rf /var/lib/apt/lists/*
COPY --from=iptables /opt/iptables /opt/iptables
