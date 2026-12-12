# Compile the writer against the exact Valhalla release whose internal structs it uses.
ARG VALHALLA=ghcr.io/valhalla/valhalla:3.9.3@sha256:cf618ccafdead96829282acc81a70aa00947c2f28ddcf118f0194acf2fbc7e9d
FROM ${VALHALLA} AS compile
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    g++ pkgconf libboost-dev libcurl4-openssl-dev libczmq-dev libgeos-dev libluajit-5.1-dev \
    liblz4-dev libprotobuf-dev libspatialite-dev libsqlite3-dev libzmq3-dev zlib1g-dev libssl-dev \
    libtiff-dev libexpat1-dev libbz2-dev
COPY writer.cc /src/
RUN g++ -std=c++20 -O2 -o /usr/local/bin/overture-valhalla-writer /src/writer.cc \
    $(pkg-config --cflags libvalhalla) -L/usr/local/lib -lvalhalla -lprotobuf-lite -lz -llz4 -lcurl \
    -lcrypto -lssl -lexpat -lbz2 -lspatialite -lsqlite3 -lgeos_c -lluajit-5.1 -ltiff -lpthread

# The stock image plus one program and one script.
FROM ${VALHALLA}
COPY --from=compile /usr/local/bin/overture-valhalla-writer /usr/local/bin/
COPY build_tiles.sh /usr/local/bin/
ENTRYPOINT ["build_tiles.sh"]
