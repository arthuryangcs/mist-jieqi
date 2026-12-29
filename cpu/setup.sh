#!/usr/bin/env bash
# Run once on the training host. All writes stay under cpu/.runtime.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .runtime
cd .runtime
tag=AB-JChess-20261215
commit=a231caae033a26ebc4a493f3a6e604bc105761f0
repo=https://github.com/lxsgx23/AB-JChess
if [[ ! -d ab/.git ]]; then
  git clone --depth=1 --branch "$tag" "$repo.git" ab
fi
test "$(git -C ab rev-parse HEAD)" = "$commit"
test -z "$(git -C ab status --porcelain --untracked-files=normal)"
if [[ ! -f release.zip ]]; then
  curl -fSL --retry 3 "$repo/releases/download/$tag/$tag.zip" -o release.part
  mv release.part release.zip
fi
python3 - <<'PY'
import hashlib,zipfile,pathlib,tempfile
p=pathlib.Path("release.zip")
if hashlib.sha256(p.read_bytes()).hexdigest()!="c74fb415cc990d39dd15ffa55bc36458e478099f17df9444fb3fc6b925885a94":
    raise SystemExit("Incorrect release.zip SHA256")
with zipfile.ZipFile(p) as z:
    name,=[s for s in z.namelist() if s.endswith("/abjchess-20261215.nnue")]
    b=z.read(name)
if hashlib.sha256(b).hexdigest()!="7a650a6dbc0bc67a96af87b76d4c98046273d3bdd87401823fb5edadc0742ebc":
    raise SystemExit("Incorrect teacher SHA256")
weight = pathlib.Path("abjchess-20261215.nnue")
if not weight.is_file() or weight.read_bytes() != b:
    with tempfile.TemporaryDirectory(dir=".") as stage:
        tmp = pathlib.Path(stage) / weight.name
        tmp.write_bytes(b)
        tmp.replace(weight)
PY
if [[ ${1:-} == --sources-only ]]; then exit 0; fi
if [[ ! -x venv/bin/python ]]; then python3 -m venv venv; fi
venv/bin/python -m pip install "numpy==1.26.4"
if [[ $(uname) == Linux ]]; then
  venv/bin/python -m pip install "torch==2.8.0" --index-url https://download.pytorch.org/whl/cpu
else
  venv/bin/python -m pip install "torch==2.8.0"
fi
bash ../build.sh
