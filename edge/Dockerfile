# Static, single-file edge agent (musl): copy one binary to the range box, no runtime needed.
# Build from the repo root:  docker build -f edge/Dockerfile -t redline-edge .
FROM rust:1-alpine AS build
RUN apk add --no-cache musl-dev
WORKDIR /src/edge
COPY edge/Cargo.toml edge/Cargo.lock* ./
COPY edge/src src
COPY testdata/real/ardusub_bench.tlog /src/testdata/real/ardusub_bench.tlog
RUN cargo test --release && cargo build --release && strip target/release/redline-edge

FROM alpine:3.21
RUN apk add --no-cache ca-certificates && adduser -D edge
COPY --from=build /src/edge/target/release/redline-edge /usr/local/bin/redline-edge
USER edge
ENTRYPOINT ["redline-edge"]
