# syntax=docker/dockerfile:1.7
# Builds the cores on a 64-bit ARM machine. NaiveProxy comes as a static
# library for musl that upstream has compiled; Alpine's clang and lld link it,
# for 32-bit ARM with the system folder in /sys7.
FROM golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS builder
RUN apk add --no-cache clang lld gcc musl-dev libgcc compiler-rt \
    && mkdir -p /sys7/etc/apk/keys \
    && cp /etc/apk/repositories /sys7/etc/apk/ \
    && cp /usr/share/apk/keys/armv7/* /sys7/etc/apk/keys/ \
    && apk add --root /sys7 --initdb --arch armv7 --no-cache --no-scripts gcc musl-dev libgcc
ADD --checksum=sha256:100310f74eb6f67694d1d0377f1c729b6a49238ce8c4de21ea2e7d3406186f8b \
    https://github.com/upx/upx/releases/download/v5.0.2/upx-5.0.2-arm64_linux.tar.xz /tmp/upx.tar.xz
RUN tar -xJf /tmp/upx.tar.xz -C /tmp && mv /tmp/upx-5.0.2-arm64_linux/upx /usr/local/bin/ && rm -r /tmp/upx*
LABEL org.opencontainers.image.source=https://github.com/thetapilla/airbox-koolshare \
      org.opencontainers.image.description="Builds sing-box for Airbox"
