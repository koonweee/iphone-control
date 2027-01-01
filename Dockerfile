FROM rust:1.99-slim-trixie@sha256:f6c4a35d21dbb3c89d7a8d056c193e94fc09037f2b58dd858b09c39a47dd02d7 AS build
WORKDIR /app
COPY Cargo.* .
RUN mkdir src && echo 'fn main(){}' > src/main.rs && cargo build --locked --release && rm src/main.rs
COPY src src
RUN touch src/main.rs && cargo build --release --locked && strip target/release/iphone-control
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /app/target/release/iphone-control /usr/local/bin/
USER 65532:65532
ENTRYPOINT ["iphone-control"]
HEALTHCHECK --interval=15s --timeout=4s --start-period=4s CMD ["iphone-control","health"]
