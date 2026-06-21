# Vertica `TIMESTAMP` / `TIMESTAMPTZ` support for the Trino Vertica connector

Trino 479's open-source Vertica connector has **no type mapping for Vertica
`TIMESTAMP` or `TIMESTAMPTZ`**. With the default `unsupported-type-handling=IGNORE`
those columns are **silently dropped** — they vanish from `DESCRIBE`, `SELECT *`,
and JDBC metadata. Upstream this is [trinodb/trino#26207](https://github.com/trinodb/trino/issues/26207)
(closed "not planned").

This repo carries a small patch to `VerticaClient` that adds the missing mappings,
plus everything needed to build and deploy it — including paths for locked-down /
air-gapped OpenShift clusters that have **no JDK image** and **no in-cluster image
builds**.

## What the patch adds
- `TIMESTAMP`  → Trino `TIMESTAMP(p)` (precision detected from the column, capped at 6 = Vertica's max)
- `TIMESTAMPTZ` → Trino `TIMESTAMP(p) WITH TIME ZONE`
- Both **read and write** mappings (so `CREATE TABLE AS` / `INSERT` into Vertica work too)

Design notes:
- `TIMESTAMP` is read from the driver's **string** form, exactly as the connector
  already reads `DATE` (the Vertica JDBC driver mishandles native temporal
  `getObject`/`getDate`). `TIMESTAMPTZ` is read via `getTimestamp()` as an instant
  anchored to UTC, mirroring the audited PostgreSQL connector.
- Pushdown is disabled on these columns (rounding happens inside Trino).

## Contents
| Path | What it is |
|---|---|
| `VerticaClient.java.patched` | Full patched source (drop-in replacement). |
| `vertica-timestamp-support.patch` | Unified diff; applies cleanly to the **trino 479** tag. |
| `Containerfile` | Build option A — compile **inside your Trino image's own JDK**; no separate JDK image. |
| `Containerfile.overlay` + `build-jar-offcluster.sh` | Build option B — compile off-cluster, image just copies the jar in. |
| `DEPLOY-jar-overlay.md` | **No-build install** — overlay the one jar via a ConfigMap + `subPath` mount (for clusters with no JDK image *and* no docker build strategy). |
| `BUILD-AND-DEPLOY.md` | Image-build options A/B in detail. |
| `SWITCH-CONNECTOR.md` | Runbook to switch the running connector and verify / roll back. |
| `pack_to_docx.py` | Stdlib air-gap transfer helper (encodes this folder into Word docs). |

## Quick start — pick by what your cluster allows
- **No in-cluster builds and/or no JDK image** → `DEPLOY-jar-overlay.md`
  (compile the jar in a throwaway pod using the Trino image's own `javac`, then
  mount it over the original connector jar — no BuildConfig, no registry push).
- **You can build images in-cluster** → `BUILD-AND-DEPLOY.md` Plan A with
  `Containerfile` (uses the Trino image's bundled JDK; no separate JDK image).
- **You build images off-cluster** → Plan B (`Containerfile.overlay` +
  `build-jar-offcluster.sh`).

Then follow `SWITCH-CONNECTOR.md` to cut over and verify.

> The connector jar is built by content-detecting the jar that contains
> `io/trino/plugin/vertica/VerticaClient.class` (it may be named e.g.
> `trino-vertica-479-services.jar`) — never by a hardcoded name.

## Verify after deploy
```sql
DESCRIBE vertica.<schema>.<table>;        -- timestamp cols now show timestamp(6)[ with time zone]
SELECT <ts_col>, <tstz_col> FROM vertica.<schema>.<table> LIMIT 5;
SELECT count(*) FROM vertica.<schema>.<table> WHERE <ts_col> >= TIMESTAMP '2024-01-01 00:00:00';
```
Remove any `unsupported-type-handling=CONVERT_TO_VARCHAR` you set as an interim workaround.

## Caveats
- **Driver string format**: the `TIMESTAMP` reader expects `yyyy-MM-dd HH:mm:ss[.ffffff]`.
  If your Vertica JDBC build emits a different layout, adjust `TIMESTAMP_READ_FORMATTER`.
- **`TIMESTAMPTZ` is returned in UTC** (instant preserved), same semantics as the PostgreSQL connector.
- **Precision** caps at microseconds (Vertica's max); columns map to `timestamp(6)`.
- **Verified on Trino 479** — compiles against the Trino image's bundled JDK and
  recovers `TIMESTAMP`/`TIMESTAMPTZ` in a live OpenShift deployment. On a different
  Trino version your build is the real check; `javac` names any offending line.

## License
Apache License 2.0. `VerticaClient.java` is derived from
[trinodb/trino](https://github.com/trinodb/trino) (Apache-2.0). See `LICENSE` and `NOTICE`.
