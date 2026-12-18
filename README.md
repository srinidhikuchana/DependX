# DependX

A small Python dependency review dashboard for student projects. One FastAPI service serves HTML, CSS and JavaScript. No database, API keys, npm build or Docker daemon is needed for the dashboard.

## Deploy on Render

1. Extract the archive. Create an empty GitHub repository and upload the contents of the DependX folder. Check that main.py, requirements.txt, index.html and render.yaml are visible at the repository root.
2. Open https://dashboard.render.com/ and choose New → Blueprint. Connect the repository, review the free web service in render.yaml and apply. Use a unique service name if needed.
3. Alternatively use New → Web Service with Python 3.12, build command `pip install -r requirements.txt` and start command `uvicorn main:app --host 0.0.0.0 --port $PORT`. Select the free instance if available. Use /health as the health check.
4. Open your service URL. Confirm the fictional demo appears, then choose Upload files → folder and select the bundled example folder. Expect one httpx pin with paths to client.py and tests/test_client.py. Advisory results depend on the live services. Export the JSON for a copy.

## Run on Windows

Install Python 3.12. In PowerShell, open the extracted DependX directory and run

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v test_dependx
.\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

Visit http://127.0.0.1:8000. On Linux or macOS use python3.12 and .venv/bin/python. Set DEPENDX_OFFLINE=1 only to disable external calls for local testing.

## Run a baseline and candidate test

Install Docker Desktop with Linux containers, start it, and use Python 3.12. From the DependX directory run

```powershell
python simulate.py example httpx 0.28.1
```

Replace example with your trusted project directory and supply one package and exact target version. The dashboard command assumes you copied simulate.py to that directory. The helper never edits the original files. It accepts simple exact pins only. It installs binary wheels into a new disposable Docker volume per run with network access, then copies Python files into a network-disabled container to run pip check and pytest if installed or unittest discovery. Include pytest in your pins for pytest projects. Each stage times out after 240 seconds. Missing tests, missing wheels, build requirements, non-Python fixtures and services can prevent a pass. Only .py files are copied. Transitive dependencies may change between installs. Inspect both logs before accepting an upgrade. Use only trusted code and packages. Containers do not guarantee isolation against hostile code.

## Coverage and privacy

- Use only repositories you own or have permission to assess. Enter owner/repo or a public GitHub URL. No OAuth or private repository token. GitHub rate limits and large trees may require uploading files instead.
- Root requirements.txt with 1–40 Python packages, including ranges and bare names, e.g. httpx==0.28.1. For advisory checks, expand Add installed versions and paste matching package==version lines from the project environment. The Docker helper still requires a fully pinned file. For projects with ranges, generate a pinned snapshot from the project's environment. GitHub scans use up to 60 small Python files on the default branch. Upload limit is 4 MB total. Choose a folder to retain import paths.
- Source is processed in memory by the server. Package names and versions are sent to OSV and PyPI. Avoid confidential code and private package names. The last six reports live in the open tab until refresh. This demo has no authentication or persistent history. Add access controls, request rate limits and isolated parsing workers before opening it to unrestricted traffic.
- OSV IDs link to advisories. No matches does not prove safety. A failed lookup is unknown. Static import tracing shows one shortest path per reachable file. It can miss dynamic imports, aliases, shadowed modules and undeclared transitive dependencies. It does not establish exploitability.
- Ranking uses advisory counts, updates and file counts as explained in the UI. Compatibility compares one latest candidate with declared pins, reverse requirements and server Python. It does not resolve all dependencies or detect every breaking API change. Alternatives are curated suggestions for selected packages. There is no trained model or automatic upgrade.
- Demo fixtures are illustrative. The hosted report never claims tests passed. The separate Docker command prints its results locally.
