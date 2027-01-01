FROM rust:1.99-slim-trixie AS build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends cmake perl build-essential
COPY Cargo.* ./
COPY src src
RUN cargo build --locked --release -j 5 && strip target/release/iphone-control

FROM python:3.12-slim-trixie AS runtime
WORKDIR /relay
COPY delegate/runtime.txt .
RUN pip install --no-cache-dir -r runtime.txt qrcode==8.2 pypng==0.20220715.0 && useradd -m -u 10001 relay
COPY --from=build /build/target/release/iphone-control /usr/local/bin/
COPY delegate/phone.py delegate/renew.py delegate/worker.py delegate/oauth_login.py delegate/onboard.py delegate/
ENV HOME=/credentials SKYDIVE_PYTHON=/usr/local/bin/python BIND=0.0.0.0
USER relay
ENTRYPOINT ["iphone-control"]

FROM runtime AS fixture
USER root
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
USER relay
COPY tests/orders_fixture.py delegate/
FROM runtime AS final
