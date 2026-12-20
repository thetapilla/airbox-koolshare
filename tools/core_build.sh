#!/bin/sh
# Builds one core inside the builder image: the source is in /src, the caches
# are in /cache, and the result goes to /out. Variables: VERSION, GO, TAGS and
# GOARCH.
set -eu
export HOME=/tmp GOOS=linux GOARM=7 GOARM64=v8.0 GOTOOLCHAIN="go$GO" GOFLAGS=-mod=readonly
export GOMODCACHE=/cache/go-mod GOCACHE=/cache/go-build
case ,$TAGS, in
    *,with_naive_outbound,*)
        # NaiveProxy needs C++, and with it a compiler for the target.
        export CGO_ENABLED=1 CC=clang CXX=clang++ CGO_LDFLAGS=-fuse-ld=lld
        if [ "$GOARCH" = arm ]; then
            CC="clang --target=armv7-alpine-linux-musleabihf --sysroot=/sys7"
            CXX="clang++ --target=armv7-alpine-linux-musleabihf --sysroot=/sys7"
        fi;;
    *) export CGO_ENABLED=0;;
esac
cd /src
go build -trimpath -buildvcs=false -o /out/sing-box.raw -tags "$TAGS" \
    -ldflags "-X 'github.com/sagernet/sing-box/constant.Version=$VERSION' $(cat release/LDFLAGS) -s -w -buildid=" ./cmd/sing-box
go version | cut -d ' ' -f 3 >/out/go
cp /out/sing-box.raw /out/sing-box
upx -qq --best --lzma /out/sing-box >/dev/null
upx -qq -t /out/sing-box >/dev/null
