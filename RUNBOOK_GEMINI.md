# Local Genie evaluation with Gemini

Use PowerShell 7 and the existing seeded project test cluster. Only use an AI Studio project with free access and billing disabled. Do not add a card or enable billing. Stop if the selected model requires a paid account. Groq is optional and must also be free. The server sends the original request and compact catalogue data to configured providers. Use the synthetic evaluation dataset only.

## 1. Server terminal

Start a fresh PowerShell session. This block uses this project's existing local PostgreSQL installation and its ignored password file. It does not read .env or contact hosted databases. If the cluster or migrations are missing, stop and prepare the local test database first.

```powershell
Set-Location D:\twiggy-genie
$ErrorActionPreference = 'Stop'
$env:Path = "$PWD\.venv\Scripts;$env:Path"
$env:DATABASE_URL = 'postgresql+psycopg://twiggy@127.0.0.1:55439/postgres'
$env:PGPASSWORD = (Get-Content -Raw .pgtest\pw).Trim()
$ctl = '.pgtest\native\package\native\bin\pg_ctl.exe'
& $ctl status -D .pgtest/db
if ($LASTEXITCODE -ne 0) {
    & $ctl start -D .pgtest/db -o '-p 55439 -h 127.0.0.1' -l .pgtest/pg.log -w
    if ($LASTEXITCODE -ne 0) { throw 'Local PostgreSQL startup failed' }
}
python -m alembic current
if ($LASTEXITCODE -ne 0) { throw 'Check local database configuration' }
```

Verify the migration is at head. In [AI Studio](https://aistudio.google.com/) check your chosen model's free availability, requests per minute and requests per day. Enter positive integers at or below those limits. Allow for any other traffic on that project. Use the model ID displayed in your account. The code default is `gemini-3.1-flash-lite`.

```powershell
$env:GENIE_PROVIDER = 'free'
$env:GENIE_MCP_BASE = 'http://127.0.0.1:18767'
$env:GENIE_MODEL = Read-Host 'Free Gemini model ID from AI Studio'
$env:GENIE_RPM = [int](Read-Host 'RPM within AI Studio allowance')
$env:GENIE_RPD = [int](Read-Host 'RPD within remaining AI Studio allowance')
if (-not $env:GENIE_MODEL.Trim() -or [int]$env:GENIE_RPM -lt 1 -or [int]$env:GENIE_RPD -lt 1) { throw 'Provide a model and positive limits' }
$env:GROQ_API_KEY = $null
$env:GEMINI_API_KEY = $null
function Read-GenieProviderKey([string]$Name) {
    $secure = Read-Host "$Name (hidden)" -AsSecureString
    try {
        if ($secure.Length -eq 0) { throw 'Empty provider key' }
        [Environment]::SetEnvironmentVariable($Name, [System.Net.NetworkCredential]::new('', $secure).Password, 'Process')
    } finally {
        $secure.Dispose()
    }
}
Read-GenieProviderKey 'GEMINI_API_KEY'
# Optional free fallback. Remove the leading # only if you want Groq.
# Read-GenieProviderKey 'GROQ_API_KEY'
try {
    python -m uvicorn app.main:app --host 127.0.0.1 --port 18767 --workers 1
} finally {
    $env:GEMINI_API_KEY = $null
    $env:GROQ_API_KEY = $null
    $env:PGPASSWORD = $null
}
```

Leave this terminal running. The key is hidden during entry but necessarily exists as plaintext in the server process environment. Do not print environment variables, enable HTTP debug logging, use setx or save provider keys in files. Stop with Ctrl+C and close the terminal after the run.

## 2. Evaluation terminal

Open a separate PowerShell window. The runner requires local database access for auditing and no provider keys.

```powershell
Set-Location D:\twiggy-genie
$env:Path = "$PWD\.venv\Scripts;$env:Path"
$env:DATABASE_URL = 'postgresql+psycopg://twiggy@127.0.0.1:55439/postgres'
$env:PGPASSWORD = (Get-Content -Raw .pgtest\pw).Trim()
$env:GEMINI_API_KEY = $null
$env:GROQ_API_KEY = $null
$env:EVAL_RPM = $null
$env:EVAL_RPD = $null
python -m evals.run --real --only 1,2,4,5,6,9,10,13,20
```

Inspect the printed report and the corresponding ignored `evals/results/real-*` directory. Each intent has a JSON file containing the original turn, response, provider attempts, model IDs, fallback status, database audit and timing. Check for errors and remaining free quota before continuing. To inspect attempt counts without printing conversations or secrets, run

```powershell
$run = Get-ChildItem evals/results -Directory -Filter 'real-*' | Sort-Object Name -Descending | Select-Object -First 1
Get-ChildItem $run.FullName -Filter '*.json' | ForEach-Object {
    $row = Get-Content -Raw $_.FullName | ConvertFrom-Json
    [pscustomobject]@{ Intent = $row.id; Requests = @($row.attempts).Count; Action = $row.action; Error = $row.error_code }
}
```

Resume the latest real run to process the remaining intents. Completed behavioural failures stay in the report. Transport and provider errors are retried with fresh eval users. Run one evaluator at a time.

```powershell
python -m evals.run --real --resume
$env:PGPASSWORD = $null
```

## Interpretation

- Estimate 1–4 provider requests per intent before retries, or 40–160 for the full set. This is a planning estimate until measured. Up to eight model rounds are allowed, with up to three attempts per configured provider per round. Each retry and fallback consumes a pacing slot. Check the actual attempts before resuming.
- GENIE_RPM and GENIE_RPD govern server attempts. The rolling 24-hour counter is in memory and resets on restart. Provider quotas remain authoritative. EVAL_RPM and EVAL_RPD instead pace intent starts. Tool calls are a separate count.
- The real simulator sends exactly one chat message. It stops for questions, never supplies a dish ID or checkout prompt, and approves only a matching preview. The high-value second decision uses the preview's exact integer paise. Profiles initialize users and expected labels are used only for scoring. Check incomplete replies manually. An empty cart alone does not prove a correct refusal.
- The cost field assumes free accounts. It is not a billing measurement. No-key scripted runs remain available with a FakeLLM server and `python -m evals.run --genie`. Keep these results separate.
