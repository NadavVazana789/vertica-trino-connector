# Builds a Trino image whose Vertica connector understands TIMESTAMP / TIMESTAMPTZ.
#
# NO separate JDK image required. The official Trino image already bundles a full
# JDK (its Dockerfile copies the whole $JAVA_HOME, incl. javac + jar, and puts it
# on PATH). So we compile the patched class INSIDE the Trino image itself, then
# splice the new .class back into the connector jar. No Maven, no internet, no
# dependency resolution, no extra base image -> works with an in-cluster
# `oc start-build` (docker strategy) when the ONLY image you have is your Trino.
#
#   TRINO_IMAGE = the Trino 479 image you run today (must be in your registry)
#   Build context = this file + VerticaClient.java  (the patched one)
#
# The target connector jar is auto-detected by the class it contains -- it may be
# named e.g. trino-vertica-479-services.jar, not trino-vertica-479.jar.
#
# Quick check that your image really has javac (it should):
#   oc run jdkchk --rm -it --restart=Never --image=<TRINO_IMAGE> -- \
#       sh -lc 'ls "$JAVA_HOME/bin" | grep -E "javac|^jar$"'
# If it does NOT, your image was slimmed -> use Containerfile.overlay (Plan B).

ARG TRINO_IMAGE=trinodb/trino:479

# ---- stage 1: compile against the jars already in the image, using its own JDK
FROM ${TRINO_IMAGE} AS builder
USER root
WORKDIR /build
COPY VerticaClient.java /build/src/io/trino/plugin/vertica/VerticaClient.java
RUN set -eu; \
    CP="$(printf '%s:' /usr/lib/trino/plugin/vertica/*.jar /usr/lib/trino/lib/*.jar)"; \
    "$JAVA_HOME/bin/javac" -encoding UTF-8 -classpath "$CP" -d /build/classes \
        /build/src/io/trino/plugin/vertica/VerticaClient.java; \
    VJAR=""; for j in /usr/lib/trino/plugin/vertica/*.jar; do \
        "$JAVA_HOME/bin/jar" tf "$j" | grep -qx io/trino/plugin/vertica/VerticaClient.class && { VJAR="$j"; break; }; \
    done; \
    [ -n "$VJAR" ] || { echo "ERROR: no jar contains VerticaClient.class"; exit 1; }; \
    cp "$VJAR" /build/trino-vertica-patched.jar; \
    ( cd /build/classes && "$JAVA_HOME/bin/jar" uf /build/trino-vertica-patched.jar \
        io/trino/plugin/vertica/VerticaClient*.class ); \
    echo "Patched connector jar: $(basename "$VJAR")"

# ---- stage 2: overlay the patched jar onto a clean copy of the same image
FROM ${TRINO_IMAGE}
USER root
COPY --from=builder /build/trino-vertica-patched.jar /tmp/trino-vertica-patched.jar
RUN set -eu; \
    VJAR=""; for j in /usr/lib/trino/plugin/vertica/*.jar; do \
        "$JAVA_HOME/bin/jar" tf "$j" | grep -qx io/trino/plugin/vertica/VerticaClient.class && { VJAR="$j"; break; }; \
    done; \
    [ -n "$VJAR" ] || { echo "ERROR: no jar contains VerticaClient.class"; exit 1; }; \
    cp /tmp/trino-vertica-patched.jar "$VJAR"; \
    chmod 0644 "$VJAR"; \
    rm -f /tmp/trino-vertica-patched.jar
# Restore the runtime user (OpenShift's restricted SCC overrides the uid anyway)
USER trino:trino
