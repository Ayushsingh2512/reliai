# Hosted ReliAI workbench

This deployment runs the regular FastAPI and Vite application with its existing
account sign-in, permissions, and incident routes. It uses a separate database,
JWT signing key, Render service and Vercel project from the public viva demo.

1. Create a fresh Neon Free PostgreSQL database named `reliai_app`. Copy the
   direct connection URL with pooling off.
2. Import `render.application.yaml` from `codex/hosted-app` as a new Render
   Blueprint. Set `DATABASE_URL` to the copied URL and set `CORS_ORIGINS` to
   a JSON array containing the exact hosted frontend HTTPS origin.
3. In Render, set `BOOTSTRAP_ADMIN_EMAIL` to your sign-in email and
   `BOOTSTRAP_ADMIN_PASSWORD` to a fresh strong password of 8 to 72 UTF-8 bytes.
   The startup script creates the account once. Clear the bootstrap variables
   after confirming sign-in. They do not change an existing account.
4. On the Vercel Hobby project, deploy the contents of `frontend` using
   `frontend/vercel.application.json` as `vercel.json`. Set
   `VITE_MANAGED_ACCOUNTS=true` at build time. The `/api/v1` rewrite must
   target the assigned Render origin. Keep the rewrite before the SPA fallback
   so refresh and sign-out can use the same-origin HTTP-only cookie.
5. Check `/health/ready`, sign in in a fresh browser, reload the dashboard,
   and sign out. Unauthenticated users should be returned to sign-in.

Registration is closed. The separate free deployment does not include
Prometheus, the sample microservices, Redis, workers or Beat. Screens backed by
those components will only show the data available to the hosted database.
Start with a new database. Leave the existing Docker database and viva database
in their current environments.
