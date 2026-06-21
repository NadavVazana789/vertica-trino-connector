# Switching Trino from the stock Vertica connector to the timestamp-aware one

This is the step-by-step runbook for **replacing the connector that currently runs
in your OpenShift Trino with the patched build** (the one that maps Vertica
`TIMESTAMP` / `TIMESTAMPTZ`). Do this on the closed network after you have decoded
the transfer bundle (see `TRANSFER-GUIDE.md`).

> Mental model: you are **not** changing your catalog name, JDBC URL, credentials,
> or `connector.name`. You are swapping the connector **plugin jar** that ships
> inside the Trino image, by deploying a new image tag and rolling the pods. The
> only catalog change is *removing* the `CONVERT_TO_VARCHAR` workaround if you
> added it earlier.

> **If your cluster disallows in-cluster image builds** (docker build strategy off)
> **and/or has no JDK image:** do **not** build an image. Use **`DEPLOY-jar-overlay.md`**
> instead — it compiles the jar in a throwaway pod and mounts it over the original
> with a ConfigMap, no build of any kind. In that case steps 1 and 3 below
> (build image / `oc set image`) are replaced by the overlay; steps 0, 4, 5, 6
> (back up, catalog cleanup, verify, rollback) still apply.

---

## 0. Before you start — collect facts and back up

```bash
# What is running now?
oc project <your-trino-namespace>
oc get pods -l app=trino                      # adjust label to your deployment
oc get deploy,statefulset -o wide | grep -i trino

# Record the CURRENT image tag (this is your rollback target). Write it down.
oc get deploy/trino-coordinator -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
oc get deploy/trino-worker      -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'

# Find the Vertica catalog (a file like vertica.properties inside a ConfigMap or Secret).
oc get cm -o name | xargs -I{} sh -c 'echo "== {} =="; oc get {} -o yaml | grep -l vertica' 2>/dev/null
oc get cm <trino-catalog-cm> -o yaml > backup-catalog-$(date +%F).yaml
```

Note which object holds the catalog (ConfigMap vs Secret) and the exact key name
(e.g. `vertica.properties`). You will need it in step 4.

> If you deploy Trino via the **Helm chart or an operator**, your image tag and
> catalog live in the chart `values`/CR, not in raw Deployments. Make the same
> changes there instead of `oc set image` / `oc edit cm`.

---

## 1. Build the patched image

Follow `BUILD-AND-DEPLOY.md`. Build it as a **new, distinct tag** in your internal
registry — do **not** overwrite the tag you are running now (you want a clean
rollback):

```
<internal-registry>/<project>/trino:479-vertica-ts1
```

Confirm the build actually patched the jar. The `Containerfile` build prints a line
like `Patched: trino-vertica-479.jar`. You can also check the finished image:

```bash
oc run trino-check --rm -it --restart=Never \
  --image=<internal-registry>/<project>/trino:479-vertica-ts1 -- \
  ls -l /usr/lib/trino/plugin/vertica/ | grep trino-vertica
```

---

## 2. (Recommended) Smoke-test the new image before touching production

If you can, point a **throwaway** Trino (or a non-prod namespace) at the new image
first and run the verification queries in step 5 against a known timestamp table.
This catches any compile/runtime surprise without risking the live cluster.

---

## 3. Roll out the new image to ALL Trino nodes

The connector plugin must be **identical on the coordinator and every worker** —
never run a mixed fleet (different connector versions across nodes can break
serialization between coordinator and workers). Update them together.

```bash
NEW=<internal-registry>/<project>/trino:479-vertica-ts1

# Deployments:
oc set image deploy/trino-worker      trino=$NEW
oc set image deploy/trino-coordinator trino=$NEW
oc rollout status deploy/trino-worker
oc rollout status deploy/trino-coordinator

# (StatefulSet variant)
# oc set image statefulset/trino-worker trino=$NEW && oc rollout status statefulset/trino-worker
```

Wait until all pods are Running on the new image:

```bash
oc get pods -l app=trino -o custom-columns=NAME:.metadata.name,IMAGE:.spec.containers[0].image
```

---

## 4. Remove the varchar workaround from the catalog (only if you added it)

If, as the interim fix, you set `unsupported-type-handling=CONVERT_TO_VARCHAR` in
the Vertica catalog, **remove that line now** so Trino uses the real timestamp
mapping. If you never added it, skip this step — no catalog change is needed.

```bash
oc get cm <trino-catalog-cm> -o yaml > /tmp/catalog.yaml
# edit /tmp/catalog.yaml: delete the line  unsupported-type-handling=CONVERT_TO_VARCHAR
oc apply -f /tmp/catalog.yaml
```

A target `vertica.properties` after the switch looks like (yours will differ on
URL/credentials — leave those as they are):

```properties
connector.name=vertica
connection-url=jdbc:vertica://<host>:5433/<db>
connection-user=${ENV:VERTICA_USER}
connection-password=${ENV:VERTICA_PASSWORD}
# no unsupported-type-handling line needed anymore
```

**Catalog and plugin changes require a restart** to take effect. If you changed the
ConfigMap in this step, restart the pods so they remount it:

```bash
oc rollout restart deploy/trino-worker deploy/trino-coordinator
oc rollout status  deploy/trino-worker deploy/trino-coordinator
```

(If you skipped step 4, the step-3 rollout already restarted everything — nothing
more to do.)

---

## 5. Verify the switch worked

Connect with the Trino CLI / your SQL client and run:

```sql
-- 1) Timestamp columns now have their REAL type (were missing/dropped before):
DESCRIBE vertica.<schema>.<table>;
--    expect: ts_col   timestamp(6)
--            tstz_col timestamp(6) with time zone

-- 2) Values come back as timestamps, not varchar, and not dropped:
SELECT <ts_col>, <tstz_col> FROM vertica.<schema>.<table> LIMIT 5;

-- 3) Native timestamp predicates / arithmetic work:
SELECT count(*) FROM vertica.<schema>.<table>
WHERE <ts_col> >= TIMESTAMP '2024-01-01 00:00:00';
```

Pass criteria:
- `DESCRIBE` lists the timestamp columns with a `timestamp(...)` type (before the
  switch they were absent or showed as `varchar`).
- `SELECT` returns timestamp values (compare a few rows against the same query run
  directly in Vertica — they must match to the microsecond).

If a column still shows as `varchar`, the old workaround is still in the catalog
(redo step 4). If a column is still **missing**, the pods are still on the old
image (recheck step 3).

---

## 6. Rollback (if anything looks wrong)

Rollback is just pointing back at the old image tag and restoring the catalog:

```bash
OLD=<the image tag you recorded in step 0>
oc set image deploy/trino-worker      trino=$OLD
oc set image deploy/trino-coordinator trino=$OLD
# if you edited the catalog, restore it:
oc apply -f backup-catalog-<date>.yaml
oc rollout restart deploy/trino-worker deploy/trino-coordinator
oc rollout status  deploy/trino-worker deploy/trino-coordinator
```

Because you deployed the patched build under a **new tag** and kept the old one,
rollback is immediate and safe.

---

## Notes / gotchas
- **Same version across nodes** — coordinator and all workers must run the exact
  same image. Don't do a partial rollout.
- **Catalog changes need a pod restart** — Trino reads `*.properties` at startup.
- **No driver change** — this uses the Vertica JDBC driver already bundled with the
  connector; you are not changing JDBC URLs or credentials.
- **TIMESTAMPTZ is returned in UTC** (the instant is preserved). If your users
  expect a specific session zone, set it client-side / via session properties.
- **Precision** — Vertica tops out at microseconds; columns map to `timestamp(6)`.
- Full background on what changed and why: see `BUILD-AND-DEPLOY.md` and the patch
  itself (`vertica-timestamp-support.patch`).
```
