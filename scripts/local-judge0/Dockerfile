FROM --platform=linux/arm64 debian:bookworm-slim AS isolate
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gcc libc6-dev libcap-dev libseccomp-dev make pkg-config
WORKDIR /src
RUN curl -fsSL https://codeload.github.com/ioi/isolate/tar.gz/refs/tags/v2.4 -o /tmp/isolate.tar.gz \
    && echo 'e15c4e66d2049964e094efeb4299f88af894c97f233c4b8cd6502010ca9bd01e  /tmp/isolate.tar.gz' | sha256sum -c - \
    && tar -xzf /tmp/isolate.tar.gz --strip-components=1 \
    && make isolate LDFLAGS=-static

FROM --platform=linux/arm64 python:3.12.16-alpine AS python
FROM --platform=linux/arm64 node:24.17.0-alpine AS node
RUN npm install --prefix /typescript --no-audit --no-fund --ignore-scripts --save-exact \
    typescript@5.9.3 @types/node@24.19.5 undici-types@7.24.6

FROM --platform=linux/arm64 eclipse-temurin:21-jdk-alpine@sha256:c07bb82e004a166b5d3d63b84ad70e2e822f228505e2e0c0b8dfdc2890d22f13 AS java
RUN jlink --add-modules java.base,java.compiler,jdk.compiler,java.logging,java.net.http,java.sql \
    --strip-debug --no-man-pages --no-header-files --output /java
RUN wget -q https://repo1.maven.org/maven2/com/h2database/h2/2.3.232/h2-2.3.232.jar -O /java/h2.jar \
    && echo '8dae62d22db8982c3dcb3826edb9c727c5d302063a67eef7d63d82de401f07d3  /java/h2.jar' | sha256sum -c - \
    && chmod 644 /java/h2.jar

FROM --platform=linux/arm64 golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS go
# Precompile the standard library so submissions need neither go build nor a writable cache.
RUN set -eu; mkdir -p /go-tools/std; cd /usr/local/go/src; \
    cp ../pkg/tool/linux_arm64/compile ../pkg/tool/linux_arm64/link /go-tools/; \
    CGO_ENABLED=0 go list -export -f '{{if .Export}}{{.ImportPath}} {{.Export}}{{end}}' std > /packages; \
    while read -r pkg archive; do \
        file="$(echo "$pkg" | tr / _).a"; \
        cp "$archive" "/go-tools/std/$file"; \
        echo "packagefile $pkg=/usr/local/core241-native/go/std/$file"; \
    done < /packages > /go-tools/importcfg

FROM --platform=linux/arm64 rust:1.101.0-alpine@sha256:fe64528d8717657eee4fabfeebf47335ac9e4f3b942008276853e8e0adb12c09 AS rust
RUN cd "$(rustc --print sysroot)" \
    && target=lib/rustlib/aarch64-unknown-linux-musl \
    && mkdir -p /rust/bin /rust/$target/bin \
    && cp bin/rustc /rust/bin/ \
    && cp lib/librustc_driver-*.so /rust/lib/ \
    && cp "$target/bin/rust-lld" /rust/$target/bin/ \
    && cp -a "$target/lib" /rust/$target/

FROM --platform=linux/arm64 mcr.microsoft.com/dotnet/sdk:10.0-alpine@sha256:044eb0d119adb0b9f8a2a9ad039742d61aa70ff17a8e9d67648464250da0193e AS dotnet
RUN set -eu; cd /usr/share/dotnet; \
    mkdir -p /dotnet/shared /dotnet/ref /dotnet/lib; \
    cp -a dotnet host /dotnet/; \
    cp -a shared/Microsoft.NETCore.App /dotnet/shared/; \
    cp -a sdk/*/Roslyn/bincore /dotnet/roslyn; \
    cp packs/Microsoft.NETCore.App.Ref/*/ref/net10.0/*.dll /dotnet/ref/; \
    for dll in /dotnet/ref/*.dll; do echo "-r:/usr/local/core241-native$dll"; done > /dotnet/refs.rsp; \
    printf '{"runtimeOptions":{"tfm":"net10.0","framework":{"name":"Microsoft.NETCore.App","version":"%s"},"configProperties":{"System.Globalization.Invariant":true}}}\n' \
        "$(ls shared/Microsoft.NETCore.App)" > /dotnet/main.runtimeconfig.json; \
    cp -L /usr/lib/libstdc++.so.6 /usr/lib/libgcc_s.so.1 /usr/lib/libssl.so.3 /usr/lib/libcrypto.so.3 /dotnet/lib/

FROM --platform=linux/amd64 judge0/judge0:1.13.1
USER root
COPY --from=isolate --chmod=4755 /src/isolate /usr/local/bin/isolate
COPY --from=python /usr/local/ /usr/local/core241-native/python/
COPY --from=python /lib/ /usr/local/core241-native/lib/
COPY --from=python /usr/lib/ /usr/local/core241-native/usr-lib/
COPY --from=python /bin/busybox /usr/local/core241-native/busybox
COPY --from=node /usr/local/bin/node /usr/local/core241-native/node/bin/node
COPY --from=node /lib/ld-musl-aarch64.so.1 /usr/local/core241-native/node/lib/ld-musl-aarch64.so.1
COPY --from=node /usr/lib/libstdc++.so.6 /usr/lib/libgcc_s.so.1 /usr/local/core241-native/node/lib/
COPY --from=node /typescript/node_modules/ /usr/local/core241-native/node/node_modules/
COPY --from=dotnet /lib/ld-musl-aarch64.so.1 /lib/ld-musl-aarch64.so.1
COPY --from=java /java/ /usr/local/core241-native/java/
COPY --from=go /go-tools/ /usr/local/core241-native/go/
COPY --from=rust /rust/ /usr/local/core241-native/rust/
COPY --from=dotnet /dotnet/ /usr/local/core241-native/dotnet/
COPY python-arm64.patch /tmp/python-arm64.patch
RUN mkdir -p /run/isolate/locks \
    && printf '\nlock_root = /run/isolate/locks\n' >> /usr/local/etc/isolate \
    && patch -p1 -i /tmp/python-arm64.patch \
    && ruby -c app/jobs/isolate_job.rb \
    && rm /tmp/python-arm64.patch
USER judge0
