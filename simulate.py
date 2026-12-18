"""Compare baseline and one proposed pin in disposable Docker volumes."""
import argparse
import io
import re
import subprocess
import tarfile
import uuid
from pathlib import Path

IMAGE = "python:3.12-slim"
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)")


def normalize(name):
    return re.sub("[-_.]+","-",name).lower()


def prepare(body, name, target):
    original, proposed = [], []
    count = 0
    if not PIN.fullmatch(name+"=="+target):
        raise ValueError("Use a package name and exact version.")
    for raw in body.splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        m = PIN.fullmatch(line)
        if not m:
            raise ValueError("Simulator supports only simple package==version lines.")
        original.append(line)
        if normalize(m[1]) == normalize(name):
            count += 1
            line = m[1]+"=="+target
        proposed.append(line)
    if count != 1:
        raise ValueError("Expected exactly one matching pin.")
    return ["\n".join(lines).encode() for lines in (original,proposed)]


def snapshot(root):
    out = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=out,mode="w") as archive:
        for path in root.rglob("*.py"):
            rel = path.relative_to(root)
            if any(part.startswith(".") or part in ("venv","node_modules","site-packages") for part in rel.parts):
                continue
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            total += path.stat().st_size
            if total > 20_000_000:
                raise ValueError("Source exceeds 20 MB.")
            entry = tarfile.TarInfo(rel.as_posix())
            entry.size = path.stat().st_size
            with path.open("rb") as stream:
                archive.addfile(entry,stream)
    return out.getvalue()


def run(pins, source):
    volume = "dependx-"+uuid.uuid4().hex
    subprocess.run(["docker","volume","create",volume],check=True)
    try:
        base = ["docker","run","--rm","--name",volume,"-i","--cpus=1","--memory=768m",
                "--pids-limit=128","--cap-drop=ALL","--security-opt=no-new-privileges",
                "-v",volume+":/work","-w","/work"]
        stages = [
            ([],pins,"cat > pins.txt && python -m venv env && env/bin/pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r pins.txt"),
            (["--network=none"],source,"mkdir src && tar --no-same-owner -xf - -C src && env/bin/pip check && cd src && if ../env/bin/python -c 'import pytest'; then ../env/bin/python -m pytest -q; else ../env/bin/python -m unittest discover -s $(test -d tests && echo tests || echo .) -v 2>../results; result=$?; cat ../results; grep -Eq '^Ran [1-9][0-9]* tests? ' ../results || exit 5; exit $result; fi")
        ]
        for options,data,command in stages:
            result = subprocess.run(base+options+[IMAGE,"sh","-ec" if not options else "-c",command],
                                    input=data,timeout=240)
            if result.returncode:
                return "No tests collected" if result.returncode==5 else "Failed (see log)"
        return "Passed"
    except subprocess.TimeoutExpired:
        subprocess.run(["docker","rm","-f",volume],check=False)
        return "Timed out"
    finally:
        subprocess.run(["docker","volume","rm",volume],check=False)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("package")
    parser.add_argument("version")
    args = parser.parse_args()
    root = args.project.resolve()
    pair = prepare((root/"requirements.txt").read_text(encoding="utf-8-sig"),args.package,args.version)
    source = snapshot(root)
    results = []
    for label,pins in zip(("Baseline","Candidate"),pair):
        print(label,flush=True)
        results.append(run(pins,source))
    print("Baseline:",results[0]," | Candidate:",results[1])
    raise SystemExit(0 if results==["Passed","Passed"] else 1)
