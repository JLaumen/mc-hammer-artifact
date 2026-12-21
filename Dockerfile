# The artifact's image, for x86_64 and arm64 (Linux, or macOS with Docker Desktop or Podman). This file is all it
# needs: the build clones the artifact's repository (with mc-hammer, its submodule) at REF, a branch, tag, or commit,
# and downloads everything else, each download pinned by its checksum:
#   docker build -t mc-hammer-artifact .        (or: podman build -t mc-hammer-artifact .)
#   docker build -t mc-hammer-artifact - < Dockerfile
# The build downloads nuXmv 2.2.0, whose license (/opt/nuxmv/LICENSE.txt) allows academic, non-commercial use only
# and forbids redistribution. nuXmv runs on x86_64 only: the arm64 image has no nuXmv.

FROM ubuntu:24.04 AS base
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils \
    && rm -rf /var/lib/apt/lists/*
# Downloads resume where a dropped connection left them.
RUN printf '#!/bin/sh\nfor i in 1 2 3 4 5 6 7 8 9 10; do curl -fsSL -C - -o "$2" "$1" && exit 0; sleep 10; done; exit 1\n' \
        > /usr/local/bin/fetch && chmod +x /usr/local/bin/fetch

# The artifact's repository, the RERS programs unpacked and COMMIT recording what was built; mc-hammer, its
# submodule, apart in /mc-hammer.
FROM base AS source
ARG REPO=https://github.com/JLaumen/mc-hammer-artifact.git
ARG REF=v1.0
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN set -e; git init -q /artifact; cd /artifact; \
    git fetch -q --depth 1 "$REPO" "$REF"; git checkout -q FETCH_HEAD; \
    git submodule -q update --init --depth 1; \
    echo "$(git rev-parse HEAD) ($REPO $REF)" > COMMIT; \
    rm -rf .git mc-hammer/.git .gitmodules .gitignore .dockerignore; \
    mkdir benchmarks/rers; tar -xJf benchmarks/rers.tar.xz -C benchmarks/rers --strip-components=1; \
    rm benchmarks/rers.tar.xz; mv mc-hammer /mc-hammer

# The AIR6110 wheel brake system (Bozzano et al., CAV 2015): the benchmarks/ of its artifact package from FBK.
FROM base AS wbs
RUN set -e; fetch https://es-static.fbk.eu/projects/air6110/download/wbs_artifact_package.tar.gz /tmp/wbs.tar.gz; \
    echo "2966fdd527efdf64d668fb0702353f3d3cdaafaca8350499bd527442b59e1007  /tmp/wbs.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/wbs.tar.gz -C /tmp wbs_artifact_package/benchmarks wbs_artifact_package/README.txt; \
    mv /tmp/wbs_artifact_package/benchmarks /wbs; mv /tmp/wbs_artifact_package/README.txt /wbs/; \
    rm -rf /tmp/wbs.tar.gz /tmp/wbs_artifact_package

# HWMCC'25's bit-level models (10.5281/zenodo.17428464), in benchmarks/hwmcc25-benchmarks-bitlevel-{safety,live}/.
FROM base AS hwmcc
RUN set -e; for set in safety:3c64b406411a92473b25f79f4780e891 live:bca0aa61681b521dd3d613ef4494b42a; do \
        name=hwmcc25-benchmarks-bitlevel-${set%%:*}; \
        fetch "https://zenodo.org/records/17428464/files/$name.tar.gz?download=1" /tmp/$name.tar.gz; \
        echo "${set#*:}  /tmp/$name.tar.gz" | md5sum -c -; \
        mkdir -p /hwmcc/$name; tar -xzf /tmp/$name.tar.gz -C /hwmcc/$name; rm /tmp/$name.tar.gz; \
    done

# Certifaiger and Caketaiger as in Caketaiger's artifact (10.5281/zenodo.23428206): its image for this architecture
# holds the executables and scripts in app/bin/; aigsim is built from its AIGER sources for Certifaiger's check_sat.
FROM base AS checkers
RUN apt-get update && apt-get install -y --no-install-recommends unzip gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
RUN fetch "https://zenodo.org/records/23428206/files/caketaiger.zip?download=1" /tmp/caketaiger.zip \
    && echo "c1f09c816bce0690869388ce95fda5ca  /tmp/caketaiger.zip" | md5sum -c -
RUN set -e; cd /tmp; \
    arch=$(dpkg --print-architecture | sed 's/amd64/amd/; s/arm64/arm/'); \
    mkdir image fs /opt/checkers; \
    unzip -p caketaiger.zip "caketaiger/caketaiger-$arch.tar.xz" | tar -xJ -C image; \
    for layer in $(sed 's/.*"Layers":\[\([^]]*\)\].*/\1/; s/[",]/ /g' image/manifest.json); do \
        tar -xf "image/$layer" -C fs --wildcards 'app/bin/*' 'app/src/aiger/*' \
            app/src/certifaiger/scripts/check_sat.in 2>/dev/null || true; \
    done; \
    for f in aigsplit aigtoaig aigtocnf cadical cake_lrup caketaiger certifaiger runlim \
             caketaiger.sh certifaiger.sh limit.sh; do install -m 755 fs/app/bin/$f /opt/checkers/; done; \
    install -m 755 fs/app/src/certifaiger/scripts/check_sat.in /opt/checkers/check_sat; \
    gcc -O3 -o /opt/checkers/aigsim fs/app/src/aiger/aigsim.c fs/app/src/aiger/aiger.c; \
    rm -rf image fs

# nuXmv 2.2.0 from FBK, on x86_64.
FROM base AS nuxmv
RUN set -e; mkdir /opt/nuxmv; if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        fetch https://nuxmv.fbk.eu/downloads/2.2.0/nuXmv-2.2.0-linux64.tar.xz /tmp/nuxmv.tar.xz; \
        echo "d31709895ae2d7737e1e3c59eec9442c76527d2273380eaff6f3aea8cce9f946  /tmp/nuxmv.tar.xz" | sha256sum -c -; \
        tar -xJf /tmp/nuxmv.tar.xz -C /opt/nuxmv --strip-components=1; rm /tmp/nuxmv.tar.xz; \
    fi

FROM base
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-matplotlib python3-tqdm tini \
    && rm -rf /var/lib/apt/lists/*
ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH MPLCONFIGDIR=/tmp/matplotlib PYTHONDONTWRITEBYTECODE=1
RUN curl -fsSL --retry 3 \
        "https://github.com/leanprover/elan/releases/download/v4.5.0/elan-$(uname -m)-unknown-linux-gnu.tar.gz" \
        | tar -xz -C /tmp \
    && /tmp/elan-init -y --no-modify-path --default-toolchain none && rm /tmp/elan-init
WORKDIR /artifact
# mc-hammer with rIC3 (`lake build` downloads the pinned rIC3-mc-hammer release), and the shared library that
# `lake lean` loads for the tactics.
COPY --from=source /mc-hammer/ mc-hammer/
RUN cd mc-hammer && elan default "$(cat lean-toolchain)" \
    && lake build MCHammer MCHammer.ModelCheck mc-hammer ric3 \
    && echo "import MCHammer.ModelCheck" > /tmp/Warm.lean && lake lean /tmp/Warm.lean && rm /tmp/Warm.lean
COPY --from=hwmcc /hwmcc/ benchmarks/
COPY --from=wbs /wbs/ benchmarks/wbs/
COPY --from=checkers /opt/checkers/ /opt/checkers/
COPY --from=nuxmv /opt/nuxmv/ /opt/nuxmv/
COPY --from=source /artifact/ ./
# tini as the init process: it forwards `docker stop` to the scripts and reaps the processes they orphan.
ENTRYPOINT ["/usr/bin/tini", "--", "python3", "/artifact/scripts/run.py"]
CMD ["--help"]
