# Hosted viva demo

The static Vite site uses the FastAPI demo entry point on Render and a fresh
Neon PostgreSQL database. Examiners enter as guests and can open the seeded S1
incident and its saved offline diagnosis. The HTTP server exposes only the
reads this workflow needs. Startup reuses the local S1 fixture and persists the
offline diagnosis once, with the metric and log citations.

## Free-tier setup

1. In a Neon Free workspace, create a fresh PostgreSQL project and name its
   database `reliai_viva`. Select a direct connection in Neon’s Connect dialog.
2. In a Vercel Hobby workspace, create a Vite project rooted at `frontend`.
   Use the deployment branch `codex/viva-demo` for the public production
   deployment. Reserve its `.vercel.app` origin for the next step.
3. Deploy `render.yaml` from `codex/viva-demo` to a Render Free web service.
   Supply `DATABASE_URL` and `CORS_ORIGINS` in Render. Copy the direct Neon URL
   for `reliai_viva` with connection pooling off. Paste it as provided by Neon.
   The hosted app selects the async driver and enforces certificate verification. Set
   `CORS_ORIGINS` to a JSON array containing the exact Vercel origin, without a
   trailing slash. Render generates the JWT secret. Keep both secrets in Render.
4. Once Render reports healthy, set `VITE_PUBLIC_DEMO_API_URL` in Vercel to the
   public Render origin and deploy the frontend. This variable is public and
   contains only the HTTPS origin.

The Render startup command serializes Alembic upgrades with a database lock.
Both the migration and the application verify the database certificate and
hostname with the host's trusted certificates. No custom `root.crt` is required.
The service reports ready after startup has seeded and loaded the saved
diagnosis. The demo has no Redis service, background worker, live collector,
provider call, or experiment runner. Use a workspace without billable
overages for the demo.

## Acceptance

Open the Vercel domain in a fresh browser session. The dashboard should show
the S1 checkout incident under Synthetic incidents. Open it and follow the
metric and log citations in the saved offline diagnosis. Reload its incident
URL to reproduce the same case. The API readiness path is `/health/ready`.
The Render service may have to wake up on the first visit.

The focused API permission check from PowerShell uses no database:

```powershell
$env:ENVIRONMENT = 'hosted-demo'
$env:PYTHONPATH = 'backend'
$env:DATABASE_URL = 'postgresql://demo@ep-demo.neon.tech/reliai_viva'
python -m pytest -q -p no:cacheprovider --noconftest tests/test_hosted_demo.py
```
