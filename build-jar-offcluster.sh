#!/usr/bin/env bash
# Plan B helper: build the patched trino-vertica jar OFF-cluster (open side).
# Requires a JDK 23 and the stock Trino 479 jars; needs NO Maven.
# Output: ./trino-vertica-patched.jar  -> transfer in, build with Containerfile.overlay.
#
# Usage:
#   export JAVA_HOME=/path/to/jdk-23
#   export TRINO_HOME=/path/to/unpacked/trino-server-479   # must contain lib/ and plugin/vertica/
#   ./build-jar-offcluster.sh [VerticaClient.java.patched]
#
# Where to get TRINO_HOME:
#   - from the image:  docker create --name t <TRINO_IMAGE> && docker cp t:/usr/lib/trino ./trino && docker rm t
#                      (then TRINO_HOME=./trino)
#   - or download:     trino-server-479.tar.gz from Maven Central
#                      (repo1.maven.org/maven2/io/trino/trino-server/479/), untar.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${1:-$HERE/VerticaClient.java.patched}"
: "${JAVA_HOME:?Set JAVA_HOME to a JDK 23}"
: "${TRINO_HOME:?Set TRINO_HOME to an unpacked trino-server-479 (has lib/ and plugin/vertica/)}"
test -x "$JAVA_HOME/bin/javac"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/src/io/trino/plugin/vertica"
cp "$SRC" "$work/src/io/trino/plugin/vertica/VerticaClient.java"

CP="$(printf '%s:' "$TRINO_HOME"/plugin/vertica/*.jar "$TRINO_HOME"/lib/*.jar)"
"$JAVA_HOME/bin/javac" -encoding UTF-8 -classpath "$CP" -d "$work/classes" \
    "$work/src/io/trino/plugin/vertica/VerticaClient.java"

VJAR=""
for j in "$TRINO_HOME"/plugin/vertica/*.jar; do
  "$JAVA_HOME/bin/jar" tf "$j" | grep -qx io/trino/plugin/vertica/VerticaClient.class && { VJAR="$j"; break; }
done
[ -n "$VJAR" ] || { echo "ERROR: no jar under $TRINO_HOME/plugin/vertica contains VerticaClient.class"; exit 1; }
echo "connector jar: $(basename "$VJAR")"
cp "$VJAR" "$HERE/trino-vertica-patched.jar"
( cd "$work/classes" && "$JAVA_HOME/bin/jar" uf "$HERE/trino-vertica-patched.jar" \
    io/trino/plugin/vertica/VerticaClient*.class )
echo "Built $HERE/trino-vertica-patched.jar  (from $(basename "$VJAR"))"
