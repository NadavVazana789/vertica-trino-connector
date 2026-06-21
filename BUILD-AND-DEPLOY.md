# Trino 479 — Vertica connector TIMESTAMP / TIMESTAMPTZ support

## Problem
Trino 479's OSS Vertica connector has no type mapping for Vertica `TIMESTAMP` or
`TIMESTAMPTZ`. With the default `unsupported-type-handling=IGNORE`, those columns
are **silently dropped** (they vanish from `DESCRIBE`, `SELECT *`, and JDBC
metadata). Tracked upstream as trinodb/trino#26207 (closed "not planned").

## What this patch does
Adds the missing mappings to `VerticaClient`:
- `TIMESTAMP`  ->  Trino `TIMESTAMP(p)` (p detected from the column, capped at 6 = Vertica's max)
- `TIMESTAMPTZ` -> Trino `TIMESTAMP(p) WITH TIME ZONE`
- Read **and** write mappings (so `CREATE TABLE AS` / `INSERT` into Vertica work too).

Design notes:
- Reads `TIMESTAMP` from the driver's **string** form, exactly like the connector
  already does for `DATE` (the Vertica JDBC driver mishandles native temporal
  `getObject`/`getDate`). `TIMESTAMPTZ` is read via `getTimestamp()` as an instant
  and anchored to UTC, mirroring the audited PostgreSQL connector.
- Pushdown is disabled on these columns (rounding happens inside Trino).

Files in this bundle:
- `vertica-timestamp-support.patch` — unified diff, applies to the **trino 479 tag**.
- `VerticaClient.java.patched` — the full patched file (drop-in replacement).
- `Containerfile` — **Plan A** image build (no separate JDK image needed).
- `Containerfile.overlay` + `build-jar-offcluster.sh` — **Plan B** (off-cluster compile).
- `DEPLOY-jar-overlay.md` — **Plan C**: no image build at all (see below).

> **Cluster won't let you build images?** (docker build strategy disabled, no JDK
> image.) Skip image building entirely and use **`DEPLOY-jar-overlay.md`** (Plan C):
> compile the jar in a throwaway pod with the Trino image's own JDK and mount it
> over the original with a ConfigMap. Only `oc run`/`oc cp`/`oc exec` + a Deployment
> edit — no BuildConfig, no registry push. This is the path for the most locked-down
> clusters; Plans A/B below assume you *can* produce an image.

---

## You have no JDK image in OpenShift — that's fine

You do **not** need one. The official Trino image already bundles a **full JDK**
(its Dockerfile copies the entire `$JAVA_HOME`, including `javac` and `jar`, and
puts it on `PATH`). So the patched connector is compiled **inside your existing
Trino image** and spliced back into the connector jar. The only image involved is
the Trino image you already run.

30-second confirmation that your image has `javac`:
```bash
oc run jdkchk --rm -it --restart=Never --image=<internal-registry>/trino:479 -- \
    sh -lc 'ls "$JAVA_HOME/bin" | grep -E "javac|^jar$"'
```
- Prints `javac` and `jar`  ->  use **Plan A** (below).
- Prints nothing (image was slimmed)  ->  use **Plan B**.

---

## Plan A (recommended): build in-cluster using the Trino image's own JDK

No Maven, no internet, no dependency resolution, **no JDK image** — just your
Trino image and an `oc` docker-strategy build.

```bash
# build context = the Containerfile + the patched source under the expected name
cp VerticaClient.java.patched VerticaClient.java

oc new-build --binary --strategy=docker --name=trino-vertica-ts \
    --build-arg=TRINO_IMAGE=<internal-registry>/trino:479
oc start-build trino-vertica-ts --from-dir=. --follow
```
Watch the log for `Patched: trino-vertica-479.jar`. The output ImageStream
(`trino-vertica-ts:latest`) is your patched Trino image.

> What it does: `FROM <your trino image> AS builder` compiles `VerticaClient.java`
> against the jars already in `/usr/lib/trino`, updates the connector jar, then a
> second `FROM <your trino image>` overlays that jar. One image in, one image out.

Then deploy it — see **SWITCH-CONNECTOR.md** (point coordinator + workers at the
new image and roll them).

---

## Plan B (only if your image has no javac): compile off-cluster, overlay the jar

Compile on any open-side box that has a JDK 23, ship just the resulting jar, and
let OpenShift only **copy** it in (zero tooling added to the cluster).

1. On the open side (needs JDK 23, no Maven):
   ```bash
   export JAVA_HOME=/path/to/jdk-23
   export TRINO_HOME=/path/to/unpacked/trino-server-479   # has lib/ and plugin/vertica/
   ./build-jar-offcluster.sh
   # -> produces trino-vertica-patched.jar
   ```
   Get `TRINO_HOME` either by copying it out of the image
   (`docker create --name t <img> && docker cp t:/usr/lib/trino ./trino`) or from
   `trino-server-479.tar.gz` on Maven Central.

2. Transfer `trino-vertica-patched.jar` across the air gap. It's binary, so it
   still rides in via the `.docx` toolkit (the encoder tars + base32s any file).

3. In-cluster overlay (no JDK):
   ```bash
   # build context = Containerfile.overlay + trino-vertica-patched.jar
   oc new-build --binary --strategy=docker --name=trino-vertica-ts \
       --build-arg=TRINO_IMAGE=<internal-registry>/trino:479
   oc start-build trino-vertica-ts --from-dir=. --follow   # uses Containerfile.overlay if it's the only Containerfile in the dir
   ```
   (If both Containerfiles are in the dir, build Plan B in its own folder, or
   rename `Containerfile.overlay` to `Containerfile`.)

---

## Verify after deploy
```sql
-- timestamp columns now appear with their real type:
DESCRIBE vertica.<schema>.<table>;

SELECT <ts_col>, <tstz_col>
FROM vertica.<schema>.<table>
LIMIT 5;

-- predicate + arithmetic should work natively now:
SELECT count(*) FROM vertica.<schema>.<table>
WHERE <ts_col> >= TIMESTAMP '2024-01-01 00:00:00';
```
You should NOT need `unsupported-type-handling=CONVERT_TO_VARCHAR` anymore. (If you
set it earlier as a workaround, remove it so the real mapping is used.)

## Caveats / verify against your data
- **Driver string format.** The `TIMESTAMP` reader expects `yyyy-MM-dd HH:mm:ss[.ffffff]`.
  If your Vertica JDBC build emits a different layout, run
  `SELECT CAST(<ts_col> AS VARCHAR) ...` (with the varchar workaround) once to see
  the exact text and adjust `TIMESTAMP_READ_FORMATTER` if needed.
- **TIMESTAMPTZ is rendered in UTC** (instant preserved; zone shown as UTC), same
  semantics as the PostgreSQL connector.
- **Verified on Trino 479** — compiled in-cluster with the Trino image's bundled
  JDK and confirmed recovering `TIMESTAMP`/`TIMESTAMPTZ` in a live deployment. On a
  different Trino version your build is the real check; `javac` names any line.
- **The connector jar may not be named `trino-vertica-479.jar`.** Some builds ship
  it as `trino-vertica-479-services.jar` (alongside another `trino-vertica-*` jar).
  The build steps here **detect the jar that contains
  `io/trino/plugin/vertica/VerticaClient.class`** rather than assume a name.
- Precision > 6 is rejected on write (Vertica can't store it).
```
