# Deploy with NO in-cluster build (docker build strategy disabled)

Your cluster disallows the docker build strategy and has no JDK image. Fine —
**don't build an image at all.** The connector is a single jar inside the Trino
image; we compile a patched copy of it and **overlay just that one file** into the
running pods with a ConfigMap + a `subPath` volume mount. Only `oc run`, `oc cp`,
`oc exec`, a ConfigMap, and a Deployment edit are used — no BuildConfig, no
registry push, no extra image.

Two phases: **(A) produce the patched jar**, then **(B) mount it**.

> **Older `oc` client?** If `oc wait` errors with "unknown command", ignore it —
> this guide polls with `oc get ... -o jsonpath` instead. Everything else
> (`oc run/cp/exec/set volume/rollout status`) works on old clients too.

> **Don't guess the jar name.** Some builds name the connector jar
> `trino-vertica-479-services.jar` (or similar) and ship a second `trino-vertica-*`
> jar. The patch MUST go into whichever jar actually contains
> `io/trino/plugin/vertica/VerticaClient.class`. Every step below detects that by
> content, never by a hardcoded name.

---

## Phase A — produce the patched `trino-vertica-*.jar`

You need `VerticaClient.java.patched` from this bundle. Use A1 (compile in a
throwaway pod with the Trino image's own JDK — nothing leaves the cluster) or A2
(compile off-cluster).

### A1. Compile in a throwaway pod (recommended)

```bash
NS=<your-trino-namespace>; IMG=<internal-registry>/trino:479

oc -n $NS delete pod vbuild --ignore-not-found
oc -n $NS run vbuild --image="$IMG" --restart=Never --command -- sleep 3600

# wait for it to start (works on old oc; replaces `oc wait`):
while [ "$(oc -n $NS get pod vbuild -o jsonpath='{.status.phase}' 2>/dev/null)" != "Running" ]; do
  echo "waiting for vbuild to start..."; sleep 3
done

# confirm the image really has javac (it should):
oc -n $NS exec vbuild -- sh -lc 'ls "$JAVA_HOME/bin" | grep -E "javac|^jar$"'

# copy the patched source in and CONFIRM it landed (non-empty):
oc -n $NS cp VerticaClient.java.patched vbuild:/tmp/VerticaClient.java
oc -n $NS exec vbuild -- ls -l /tmp/VerticaClient.java
```

Now detect the real jar, compile (printing any errors), and splice — this script
stops with a clear message if detection or compile fails, and only writes its
result marker on success:

```bash
oc -n $NS exec vbuild -- sh -lc '
  cd /usr/lib/trino/plugin/vertica
  TARGET=""
  for j in *.jar; do
    "$JAVA_HOME/bin/jar" tf "$j" 2>/dev/null | grep -qx io/trino/plugin/vertica/VerticaClient.class && { TARGET="$j"; break; }
  done
  if [ -z "$TARGET" ]; then echo "ERROR: no jar contains VerticaClient.class. Plugin dir is:"; ls -l; exit 1; fi
  echo "REAL CONNECTOR JAR = $TARGET"
  ls -l "$TARGET"
  mkdir -p /tmp/src/io/trino/plugin/vertica /tmp/classes /tmp/out
  cp /tmp/VerticaClient.java /tmp/src/io/trino/plugin/vertica/VerticaClient.java
  CP=$(printf "%s:" *.jar /usr/lib/trino/lib/*.jar)
  echo "--- compiling ---"
  "$JAVA_HOME/bin/javac" -encoding UTF-8 -classpath "$CP" -d /tmp/classes \
      /tmp/src/io/trino/plugin/vertica/VerticaClient.java
  rc=$?
  echo "=== javac exit code: $rc ==="
  if [ "$rc" -ne 0 ] || [ ! -f /tmp/classes/io/trino/plugin/vertica/VerticaClient.class ]; then
    echo "ERROR: compile failed (see messages above). Fix the source and retry."; exit 1
  fi
  cp "$TARGET" /tmp/out/"$TARGET"
  ( cd /tmp/classes && "$JAVA_HOME/bin/jar" uf /tmp/out/"$TARGET" io/trino/plugin/vertica/VerticaClient*.class )
  echo "$TARGET" > /tmp/out/JARNAME
  echo "PATCHED $TARGET"
'
```

Pull the patched jar out under its real name, then clean up:

```bash
JAR=$(oc -n $NS exec vbuild -- cat /tmp/out/JARNAME 2>/dev/null)
if [ -z "$JAR" ]; then echo "Build did not finish — re-read the exec output above (likely a javac error)."; else echo "connector jar = $JAR"; fi
oc -n $NS cp vbuild:/tmp/out/"$JAR" ./"$JAR"
oc -n $NS delete pod vbuild
```

`$JAR` now holds the correct name — use it throughout Phase B.

> This compiles with the Trino image's bundled JDK (verified working on Trino 479).
> If `javac` ever prints errors, they name exact lines — fix the source and re-run.

### A2. Compile off-cluster (alternative)
On any open-side JDK 23 box, run `build-jar-offcluster.sh` (see
`BUILD-AND-DEPLOY.md`, Plan B) and transfer the resulting jar in. It already
detects the jar containing `VerticaClient.class` rather than guessing the name.

---

## Phase B — mount the patched jar over the original

`$JAR` is set from Phase A (e.g. `trino-vertica-479-services.jar`). Never hardcode.

### 1. Put the jar in a ConfigMap
```bash
oc -n $NS create configmap vertica-patch --from-file="$JAR=./$JAR"
```
(Created without a size error — the connector jar is far below the ~1 MiB limit.)

### 2. Add the overlay to the coordinator and every worker
Use the exact **container name** from your pod spec (often `trino`; check with
`oc get deploy/trino-coordinator -o jsonpath='{.spec.template.spec.containers[*].name}'`).

```bash
for d in deploy/trino-coordinator deploy/trino-worker; do
  oc -n $NS set volume $d --add \
    --name=vertica-patch --type=configmap --configmap-name=vertica-patch \
    --mount-path=/usr/lib/trino/plugin/vertica/"$JAR" \
    --sub-path="$JAR" --read-only=true --default-mode=0644
done
```

If `oc set volume` rejects `--sub-path` (very old client), patch directly
(substitute your `$JAR` for both paths):
```bash
oc -n $NS patch deploy/trino-coordinator --type=strategic -p '
spec:
  template:
    spec:
      volumes:
        - name: vertica-patch
          configMap: { name: vertica-patch, defaultMode: 420 }   # 420 == 0644
      containers:
        - name: trino                # <-- your container name
          volumeMounts:
            - name: vertica-patch
              mountPath: /usr/lib/trino/plugin/vertica/trino-vertica-479-services.jar
              subPath: trino-vertica-479-services.jar
              readOnly: true
'
# repeat for deploy/trino-worker (or your StatefulSet)
```

`subPath` overlays **only that one file** — every other jar in the plugin dir is
untouched.

### 3. Roll and wait
```bash
oc -n $NS rollout restart deploy/trino-worker deploy/trino-coordinator
oc -n $NS rollout status  deploy/trino-worker deploy/trino-coordinator
```
(`rollout status` exists on old clients; no `oc wait` needed.)

### 4. Confirm the PATCHED class is the one that's loaded
```bash
POD=$(oc -n $NS get pod -l app=trino -o name | head -1)
oc -n $NS exec $POD -- sh -lc '
  cd /usr/lib/trino/plugin/vertica
  for j in *.jar; do "$JAVA_HOME/bin/jar" tvf "$j" 2>/dev/null \
    | grep "io/trino/plugin/vertica/VerticaClient.class" | sed "s|^|$j : |"; done'
```
Expect **exactly one** line, dated **today**. Two lines = two jars carry the class
(you patched the wrong one earlier) — see Troubleshooting. Then run the SQL checks
in `SWITCH-CONNECTOR.md` step 5, and remove any
`unsupported-type-handling=CONVERT_TO_VARCHAR` left in your catalog.

---

## Rollback (instant, no image involved)
```bash
for d in deploy/trino-coordinator deploy/trino-worker; do
  oc -n $NS set volume $d --remove --name=vertica-patch
done
oc -n $NS delete configmap vertica-patch
oc -n $NS rollout status deploy/trino-coordinator deploy/trino-worker
```

---

## Troubleshooting

**`oc wait: unknown command`** — old client. Replace any `oc wait ... pod/X` with:
```bash
while [ "$(oc -n $NS get pod X -o jsonpath='{.status.phase}' 2>/dev/null)" != "Running" ]; do sleep 3; done
```
For deployments use `oc rollout status deploy/...` (supported on old clients).

**`/tmp/out/JARNAME: No such file`** — the compile block aborted before finishing
(almost always a `javac` error, or no jar matched). Re-run the Phase A exec block
and read the output above that line: look for `REAL CONNECTOR JAR = …`,
`javac exit code: …`, and any compiler messages. The block now prints these and
won't write `JARNAME` unless it truly succeeded.

**Installed (file date is today) but timestamps still missing** — the loaded class
isn't your patched one. Run Phase B step 4: if **two** jars list
`VerticaClient.class`, you patched/mounted the wrong jar. Remove the overlay
(Rollback), then redo Phase A (it auto-detects the right jar) and Phase B keyed to
that `$JAR`. There must be exactly one `VerticaClient.class`, dated today.

**Column shows as `varchar` (not missing)** — that's the old workaround, not the
patch. Remove `unsupported-type-handling=CONVERT_TO_VARCHAR` from the Vertica
catalog properties and restart the pods.

**Right jar, compiles, loaded today, but the column is still dropped** — then
Vertica's JDBC driver reports the column under a `java.sql.Types` id the patch's
`switch` doesn't catch. Find the real id with this probe (uses your catalog's
`connection-url` / user / password):
```bash
oc -n $NS exec vbuild -- sh -lc 'cat > /tmp/P.java <<EOF
import java.sql.*;
public class P { public static void main(String[] a) throws Exception {
  try (Connection c=DriverManager.getConnection(a[0],a[1],a[2]);
       Statement s=c.createStatement();
       ResultSet r=s.executeQuery("SELECT * FROM "+a[3]+" LIMIT 1")) {
    ResultSetMetaData m=r.getMetaData();
    for(int i=1;i<=m.getColumnCount();i++)
      System.out.println(m.getColumnName(i)+" | jdbcType="+m.getColumnType(i)+" | typeName="+m.getColumnTypeName(i));
  }}}
EOF
CP=$(printf "%s:" /usr/lib/trino/plugin/vertica/*.jar)
"$JAVA_HOME/bin/javac" -cp "$CP" -d /tmp /tmp/P.java
"$JAVA_HOME/bin/java" -cp "/tmp:$CP" P "<connection-url>" "<user>" "<password>" "<schema>.<table>"'
```
Send the lines for your timestamp columns (e.g. `ts_col | jdbcType=93 | typeName=Timestamp`).
`93` = TIMESTAMP, `2014` = TIMESTAMPTZ (both handled). Anything else is a one-line
`switch` fix.

---

## Notes
- **All nodes must match** — apply the overlay to coordinator *and* every worker
  (and any StatefulSet). Never run a mixed fleet.
- **subPath doesn't hot-reload** — rebuild the jar later ⇒ replace the ConfigMap and
  roll the pods again.
- **Permissions** — ConfigMap files mount mode 0644, readable by the Trino user.
- **If the jar were too big for a ConfigMap** (it isn't for this connector): build
  the image off-OpenShift with `podman build`/`buildah bud` using `Containerfile`
  (needs only your Trino image), `podman push` to your registry, then `oc set image`
  — that runs the build on a host, not via the disabled OpenShift BuildConfig.
```
