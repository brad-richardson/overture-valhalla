# The Valhalla releases we support, pinned by digest. When adding one, see docs/runbook.md and
# run the tests with VALHALLA_VERSION set to it. Only the chosen one is downloaded.
ARG VALHALLA_VERSION=3.9.3
FROM ghcr.io/valhalla/valhalla:3.9.0@sha256:511c095b8caf393dccceb8b519ec96b6f85a0166b2288ba014a8a748acc5a63c AS valhalla-3.9.0
FROM ghcr.io/valhalla/valhalla:3.9.1@sha256:4fd114eb1d26b8fc2f43bcb3df234c1b63a0bf13c277405e5943d5361dc575de AS valhalla-3.9.1
FROM ghcr.io/valhalla/valhalla:3.9.2@sha256:1c68a8c0f870a018b3b04dddee4b21ef2f41d24bbda68fa7b48e2bee053d5eef AS valhalla-3.9.2
FROM ghcr.io/valhalla/valhalla:3.9.3@sha256:cf618ccafdead96829282acc81a70aa00947c2f28ddcf118f0194acf2fbc7e9d AS valhalla-3.9.3

# Compile the writer against the exact release whose internal structs it uses.
FROM valhalla-${VALHALLA_VERSION} AS compile
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-pip g++ pkgconf libboost-dev libcurl4-openssl-dev libczmq-dev libgeos-dev libluajit-5.1-dev \
    liblz4-dev libprotobuf-dev libspatialite-dev libsqlite3-dev libzmq3-dev zlib1g-dev libssl-dev \
    libtiff-dev libexpat1-dev libbz2-dev
COPY requirements.txt /src/
RUN python3 -m pip install --no-cache-dir --only-binary=:all: --require-hashes \
    --target /opt/parquet -r /src/requirements.txt
COPY writer.cc edges.cc signs.cc /src/
ARG VALHALLA_VERSION
RUN for tool in writer edges signs; do \
      g++ -std=c++20 -O2 -DOV_EXPECTED_VERSION=\"$VALHALLA_VERSION\" -o /usr/local/bin/overture-valhalla-$tool /src/$tool.cc \
      $(pkg-config --cflags libvalhalla) -L/usr/local/lib -lvalhalla -lprotobuf-lite -lz -llz4 \
      -lcurl -lcrypto -lssl -lexpat -lbz2 -lspatialite -lsqlite3 -lgeos_c -lluajit-5.1 -ltiff \
      -lpthread || exit 1; \
    done

# Keep the compiler and pip out of the tile writer.
FROM valhalla-${VALHALLA_VERSION}
COPY --from=compile /opt/parquet /opt/parquet
ENV PYTHONPATH=/opt/parquet
COPY --from=compile /usr/local/bin/overture-valhalla-writer /usr/local/bin/overture-valhalla-edges \
    /usr/local/bin/overture-valhalla-signs /usr/local/bin/
ARG VALHALLA_VERSION
ENV VALHALLA_VERSION=${VALHALLA_VERSION}
LABEL io.overture-valhalla.valhalla-version=${VALHALLA_VERSION}
COPY LICENSE /usr/local/share/doc/overture-valhalla/LICENSE
# Source archives may lose executable bits on scripts.
COPY --chmod=755 build_manifest.py build_tiles.sh build_admins.py write_license.sh /usr/local/bin/
ENTRYPOINT ["build_tiles.sh"]
