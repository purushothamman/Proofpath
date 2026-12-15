# Looker Studio & BigQuery Row Access Policies (Optional BI Layer)

ProofPath marts (`marts.mart_*` and `marts.dim_skills`) can be connected directly to Looker Studio with **database-enforced tenant isolation** via BigQuery Row Access Policies (RAPs).

## 1. Prerequisites

1. Populate `analytics/seeds/tenant_access_groups.csv` with one row per institution:
   ```csv
   tenant_id,google_group
   6a1e2b7c-1d2e-4f3a-8b9c-0d1e2f3a4b5c,placement-demo-a@college-a.edu.in
   ```
2. Run dbt with Row Access Policies enabled (`prod` target):
   ```bash
   dbt seed --target prod
   dbt build --target prod --vars '{"enable_row_access_policies": true}'
   ```
   The `apply_row_access_policies` post-hook creates:
   - `rap_platform` on every mart granting full access to `sa-api@<project>.iam.gserviceaccount.com` and `sa-dbt@<project>.iam.gserviceaccount.com`.
   - `rap_tenant_<short_id>` on tenant-scoped marts filtering `tenant_id = "<tenant_id>"` for each Google Group.
   - `rap_groups_dim_skills` (`FILTER USING (TRUE)`) on `marts.dim_skills` for all listed groups.

## 2. Looker Studio Connection Setup

1. Create a new **BigQuery** data source in Looker Studio.
2. Select project `<GCP_PROJECT_ID>`, dataset `marts`, and the desired mart (`mart_verified_shortlists`, `mart_skill_gap_heatmap`, `mart_fairness_audit`, `mart_naac_nirf_summary`).
3. **CRITICAL:** Set **Data Credentials** to **Viewer's credentials** (never Owner's credentials) so BigQuery evaluates `rap_tenant_<short_id>` against the signed-in officer's Google Group membership.
4. Label verification badges as **"Machine-verified"** (`AUTO_VERIFIED`), noting that `RESUME` (`SELF_DECLARED`) records are excluded from all marts.
