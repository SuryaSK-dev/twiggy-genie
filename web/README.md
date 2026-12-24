# Twiggy Genie web

React, TypeScript and Vite. All fonts and illustrations ship with the app.

## Local setup

Use the seeded local test database on 127.0.0.1:55439. For a fresh API process in the repository root, use the existing local test cluster and virtual environment. Choose a free API port if a server is already running.

```powershell
$env:DATABASE_URL = 'postgresql+psycopg://twiggy@127.0.0.1:55439/postgres'
$env:PGPASSWORD = (Get-Content -Raw .pgtest\pw).Trim()
$env:GENIE_PROVIDER = 'fake'
$env:GENIE_MCP_BASE = 'http://127.0.0.1:8000'
$env:WEB_ORIGINS = 'http://localhost:5173,http://127.0.0.1:5173'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Use another terminal for the web client.

```powershell
cd web
npm ci
$env:VITE_API_BASE_URL = 'http://127.0.0.1:8000'
npm run dev -- --port 5173 --strictPort
```

Open http://localhost:5173 and sign in, create an account or select Try a demo. Demo profiles use the existing evaluation-token route and create test records. FakeLLM supports menu browsing and explicit item actions. To exercise high-value consent, set a Bengaluru vegetarian demo budget of 5000 and send `add 8 D0618`. Review the cart, confirm, then type the displayed total. Only a second click submits the exact server-provided paise value.

Chat uses authenticated streaming fetch. Profile, cart edits, consent and saved preferences use REST. Reading the cart and polling order status use the backend's stateless JSON MCP endpoint with bearer authentication. The client polls active orders every ten seconds. The tab retains the bearer token and last placed order ID in sessionStorage. Signing out clears them locally. It does not revoke a token at the server. Reloading during checkout requires a fresh preview.

## Deployment settings

- Vercel Hobby: use `web` as Root Directory, Vite as framework, `npm ci` as install command, `npm run build` as build command and `dist` as output. Set `VITE_API_BASE_URL` to the public HTTPS API origin without a path, then rebuild. Browser variables are public. Never include keys or database settings.
- Render: add `WEB_ORIGINS` containing the exact HTTPS origin of the Vercel deployment, for example `https://your-project.vercel.app`. Use comma-separated origins for any additional trusted deployments. No wildcards. Restart with the new configuration. Unset means no cross-origin browser access. Keep the existing database and authentication configuration.
- Use one API worker for in-process Genie memory. When GENIE_MCP_BASE is unset, Genie uses loopback and the backend's PORT. Keep provider keys server-side only. The fake provider needs no keys.
- Validate with `npm run lint` and `npm run build` inside web. Run the Python suite from the repository root with the local test environment.
