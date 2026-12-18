import os
import ast
import asyncio
import re
import sys
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name as norm
from packaging.version import Version

app = FastAPI(title="DependX", docs_url=None, redoc_url=None)
slots = asyncio.Semaphore(3)
aliases = {"pillow":"PIL", "pyyaml":"yaml", "beautifulsoup4":"bs4",
           "scikit-learn":"sklearn", "python-dotenv":"dotenv", "opencv-python":"cv2",
           "pytorch-lightning":"pytorch_lightning","pyjwt":"jwt"}
alternatives = {"requests":"Consider HTTPX for async calls. Review timeouts and redirect handling.",
                "flask":"Evaluate FastAPI for typed APIs. Routes and middleware need migration.",
                "pillow":"For numerical image processing, compare scikit-image and review array formats.",
                "pyyaml":"Evaluate ruamel.yaml if you need comment-preserving YAML edits.",
                "urllib3":"Consider HTTPX if you want a higher-level client. Review retries."}


def parse(body, notes, ranges=None):
    if ranges is None:
        ranges = {}
    pins = {}
    for i, raw in enumerate(body.splitlines(), 1):
        line = raw.split("#")[0].strip()
        if not line:
            continue
        try:
            if len(line) > 500:
                raise ValueError()
            req = Requirement(line)
            specs = list(req.specifier)
            if req.url:
                raise ValueError()
            name = norm(req.name)
            if len(specs)==1 and specs[0].operator=="==" and "*" not in specs[0].version:
                ver = str(Version(specs[0].version))
            else:
                ver = None
                if name in ranges:
                    ranges[name] = str(SpecifierSet(",".join(filter(None,[ranges[name],str(req.specifier)]))))
                else:
                    ranges[name] = str(req.specifier)
            if name in pins and pins[name] != ver:
                raise HTTPException(422, f"Conflicting pins for {name}. Use one environment.")
            pins[name] = ver
            if req.marker or req.extras:
                notes.append(f"{name} checked as a base package regardless of extras or markers.")
        except ValueError:
            notes.append(f"Line {i} skipped. Unsupported requirement.")
    if not 1 <= len(pins) <= 40:
        raise HTTPException(422,"Provide 1–40 Python packages in requirements.txt.")
    return pins


def impact(files, pins, notes):
    modules = {}
    for file in files:
        mod = file[:-3].replace("/", ".").removesuffix(".__init__")
        modules[mod] = file
        modules[mod.removeprefix("src.")] = file
    reverse = defaultdict(set)
    roots = {aliases.get(p,p.replace("-","_")):p for p in pins}
    for file, source in files.items():
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            notes.append(f"Could not parse {file}")
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                prefix = file.split("/")[:-n.level] if n.level else []
                base = ".".join(prefix + ([n.module] if n.module else []))
                names = [base] + [(base+"."+a.name).strip(".") for a in n.names]
            else:
                continue
            for name in names:
                while name:
                    if name in modules:
                        reverse[modules[name]].add(file)
                        break
                    if name in roots:
                        reverse[roots[name]].add(file)
                    name = name.rpartition(".")[0]
    paths = {}
    for p in pins:
        queue, seen = deque([[p]]), {p}
        paths[p] = []
        while queue:
            path = queue.popleft()
            for dest in sorted(reverse[path[-1]] - seen):
                seen.add(dest)
                paths[p].append(path+[dest])
                queue.append(path+[dest])
    return paths


async def github(client, value, notes):
    match = re.fullmatch(r"(?:https://github\.com/)?([a-zA-Z0-9-]{1,39}/[\w.-]{1,100})/?",value.strip(),re.ASCII)
    if not match or match[1].split("/")[1] in (".",".."):
        raise HTTPException(422,"Enter owner/repo or a public GitHub repository URL.")
    repo = match[1].removesuffix(".git")
    resp = await client.get(f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1")
    if resp.status_code != 200:
        raise HTTPException(422,"GitHub unavailable, rate limited or repository not public. Try uploading files.")
    tree = resp.json()
    base = f"https://raw.githubusercontent.com/{repo}/HEAD/"
    excluded = {"venv",".venv","node_modules","vendor","site-packages","__pycache__"}
    entries = [x for x in tree["tree"] if x["type"]=="blob"
               and not set(x["path"].split("/")) & excluded]
    manifests = [x for x in entries if x["path"].split("/")[-1].lower()=="requirements.txt"]
    if not manifests:
        raise HTTPException(422,"No requirements.txt found in the available GitHub tree. Upload the project folder containing requirements.txt.")
    manifests.sort(key=lambda x:(x["path"].count("/"),x["path"].split("/")[-1]!="requirements.txt",x["path"]))
    manifest = manifests[0]
    path = manifest["path"]
    if len(manifests)>1 and "/" in path:
        raise HTTPException(422,"Multiple projects found. Use Upload files and select the folder containing the desired file. Options include " + ", ".join(m["path"] for m in manifests[:5]))
    if manifest.get("size",99999)>50000:
        raise HTTPException(422,f"{path} exceeds 50 KB. Upload a smaller file.")
    prefix = path.rpartition("/")[0]+"/" if "/" in path else ""
    if prefix or len(manifests)>1:
        notes.append(f"Scanning {path} and Python files under its folder only.")
    body = (await client.get(base+quote(path))).raise_for_status().text.lstrip("\ufeff")
    files = [x for x in entries if x["path"].startswith(prefix) and x["path"].endswith(".py")]
    chosen = [x["path"] for x in files if x.get("size",999999)<=60000][:60]
    if tree.get("truncated") or len(chosen)<len(files):
        notes.append("Partial repository coverage. Only the first 60 eligible Python files up to 60 KB are read.")
    async def fetch(path):
        try:
            r = await client.get(base+quote(path))
            if r.status_code==200 and len(r.content)<=60000:
                return path,r.text
        except httpx.HTTPError:
            pass
        notes.append(f"Skipped {path}")
        return path,None
    pairs = await asyncio.gather(*(fetch(f) for f in chosen))
    return repo,body,{k.removeprefix(prefix):v for k,v in pairs if v is not None}


async def osv(client, pins):
    if not pins:
        return {}
    try:
        r = await client.post("https://api.osv.dev/v1/querybatch",json={"queries":[
            {"package":{"ecosystem":"PyPI","name":p},"version":v} for p,v in pins.items()]})
        results = r.raise_for_status().json()["results"]
        if len(results)!=len(pins):
            raise ValueError()
        return {p:None if row.get("next_page_token") else [a["id"] for a in row.get("vulns",[])]
                for p,row in zip(pins,results)}
    except (httpx.HTTPError,KeyError,ValueError,TypeError):
        return dict.fromkeys(pins)


async def metadata(client, name, ver=""):
    try:
        suffix = "/"+quote(ver,safe="") if ver else ""
        r = await client.get(f"https://pypi.org/pypi/{name}{suffix}/json")
        return r.raise_for_status().json()["info"]
    except (httpx.HTTPError,ValueError,KeyError):
        return None


def conflicts(name, target, info, installed, pins):
    if not info:
        return ["Metadata unavailable"]
    reasons = []
    if info.get("yanked"):
        reasons.append("Release withdrawn")
    try:
        py = info.get("requires_python")
        if py and not SpecifierSet(py).contains(".".join(map(str,sys.version_info[:3]))):
            reasons.append("Requires Python "+py)
        for owner, data in {**installed,name:info}.items():
            if not data:
                reasons.append(f"Missing metadata for {owner}")
                continue
            for raw in data.get("requires_dist") or []:
                req = Requirement(raw)
                dep = norm(req.name)
                if owner != name and dep != name:
                    continue
                if req.marker and not req.marker.evaluate():
                    continue
                v = target if dep==name else pins.get(dep)
                if v and req.specifier and not req.specifier.contains(v,prereleases=True):
                    reasons.append(f"{owner} needs {req.name}{req.specifier}, found {v}")
    except (ValueError,KeyError):
        reasons.append("Some constraints could not be evaluated")
    return reasons


async def analyze(client, project, body, files, notes, demo=False, snapshot=""):
    ranges = {}
    pins = parse(body,notes,ranges)
    if not isinstance(snapshot,str) or len(snapshot)>100000:
        raise HTTPException(422,"Paste up to 100 KB of exact versions.")
    supplied = {}
    for raw in snapshot.splitlines():
        try:
            req = Requirement(raw.strip())
            spec, = req.specifier
            name = norm(req.name)
            if name not in pins or spec.operator!="==":
                continue
            version = str(Version(spec.version))
            if name in supplied and supplied[name]!=version:
                raise HTTPException(422,f"Multiple installed versions supplied for {name}.")
            supplied[name] = version
        except ValueError:
            continue
    for name,v in supplied.items():
        if pins[name] and Version(v)!=Version(pins[name]):
            raise HTTPException(422,f"{name} {v} differs from the repository pin. Check your environment.")
        if name in ranges and not SpecifierSet(ranges[name]).contains(v,prereleases=True):
            raise HTTPException(422,f"{name} {v} does not satisfy {ranges[name]}. Check your environment.")
        pins[name] = v
    exact = {p:v for p,v in pins.items() if v}
    if len(exact)<len(pins):
        notes.append("Version unknown for some packages. Import paths are available. Paste installed versions above and rescan for advisory and upgrade checks.")
    if supplied:
        notes.append(f"Matched {len(supplied)} installed versions from your input.")
    paths = impact(files,pins,notes)
    if not demo and os.getenv("DEPENDX_OFFLINE") == "1":
        notes.append("Offline mode. Registry and advisory data unavailable.")
    if not files:
        notes.append("No Python source files included. Module impact is unknown.")
    async def infos(items):
        return dict(zip(items,await asyncio.gather(*(metadata(client,p,v) for p,v in items.items()))))
    if demo:
        alerts = {p:["SAMPLE-01","SAMPLE-02"] if p=="requests" else [] for p in pins}
        latest = {p:{"version":v} for p,v in zip(pins,["2.32.3","3.0.0","6.0.2","8.3.4"])}
        installed = {p:{} for p in pins}
        installed["requests"]={"requires_dist":["urllib3<3"]}
    else:
        alerts, latest, installed = await asyncio.gather(osv(client,exact),infos(dict.fromkeys(pins,"")),infos(exact))
    upgrades = {p:m["version"] for p,m in latest.items() if pins[p] and m and Version(m["version"])>Version(pins[p])}
    after = dict.fromkeys(upgrades,[]) if demo else await osv(client,upgrades)
    rows = []
    for p,v in pins.items():
        ids = alerts.get(p)
        target = upgrades.get(p)
        issues = conflicts(p,target,latest[p],installed,pins) if target else []
        if target:
            if len(exact)<len(pins):
                issues.append("Other dependencies have unknown versions")
            if p in ranges and not SpecifierSet(ranges[p]).contains(target):
                issues.append("Outside declared version range")
            if after[p] is None:
                issues.append("Candidate advisory check unavailable")
            elif after[p]:
                issues.append("Candidate has known advisories")
            if Version(target).major != Version(v).major:
                issues.append("Major version change requires review")
        score = None if ids is None else min(100,(50+min(20,len(ids)*5) if ids else 0)
                +(10 if target else 0)+(min(20,len(paths[p])*4) if ids or target else 0))
        action = ("Supply installed version" if not v else "Verify current advisories" if ids is None else
                  "Review before upgrade" if issues else "Test upgrade" if target else
                  "Investigate advisories" if ids else "Check registry" if not latest[p] else "Monitor")
        rows.append(dict(name=p,current=v or ranges.get(p) or "Unspecified",unresolved=not v,constraint=ranges.get(p),latest=latest[p]["version"] if latest[p] else None,
                         target=target,paths=paths[p],alerts=ids,candidateAlerts=after.get(p),
                         issues=issues,score=score,action=action,alternative=alternatives.get(p)))
    rows.sort(key=lambda r:101 if r["score"] is None else r["score"],reverse=True)
    return dict(project=project,demo=demo,time=datetime.now(timezone.utc).isoformat(),
                python=sys.version.split()[0],files=len(files),notes=notes,rows=rows)


@app.get("/")
def home():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/health")
def health():
    return {"ok":True}


@app.post("/scan")
async def scan(request:Request):
    data = bytearray()
    async for block in request.stream():
        data.extend(block)
        if len(data)>4_000_000:
            raise HTTPException(413,"Select fewer files (4 MB total).")
    import json
    try:
        payload = json.loads(data)
        if not isinstance(payload,dict):
            raise ValueError()
    except (ValueError,RecursionError):
        raise HTTPException(400,"Invalid input")
    if slots.locked():
        raise HTTPException(429,"All scan slots busy. Retry shortly.")
    notes = []
    try:
        transport = httpx.MockTransport(lambda req: httpx.Response(503)) if payload.get("demo") or os.getenv("DEPENDX_OFFLINE") == "1" else None
        async with slots, asyncio.timeout(80), httpx.AsyncClient(transport=transport,timeout=15,limits=httpx.Limits(max_connections=8)) as client:
            if payload.get("demo"):
                return await analyze(client,"sample / checkout-api","requests==2.28.0\nurllib3==2.2.1\npyyaml==6.0.2\npytest==8.3.4",
                    {"billing.py":"import requests","api.py":"from billing import pay","jobs.py":"import billing",
                     "config.py":"import yaml","transport.py":"import urllib3","tests/test_api.py":"import api\nimport pytest"},notes,True)
            if payload.get("repo"):
                project, body, files = await github(client,str(payload["repo"]),notes)
            else:
                project, body, files = "Local project",payload.get("body"),payload.get("files",{})
                if not isinstance(body,str) or len(body)>50000 or not isinstance(files,dict) or len(files)>60 or any(
                    not k.endswith(".py") or len(k)>300 or not isinstance(v,str) or len(v)>60000 for k,v in files.items()):
                    raise HTTPException(422,"Provide requirements.txt (50 KB max) and up to 60 small Python files.")
            return await analyze(client,project,body,files,notes,snapshot=payload.get("snapshot",""))
    except (httpx.HTTPError,TimeoutError):
        raise HTTPException(503,"Network request failed or timed out. Retry with a smaller project.")
