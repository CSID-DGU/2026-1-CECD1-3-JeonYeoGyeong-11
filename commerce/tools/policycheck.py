# -*- coding: utf-8 -*-
"""경로 규칙이나 검토로는 놓치기 쉬운 위험 신호 검사.

    python -m commerce.tools.gate policy

사람과 AI의 검토는 diff를 읽는다. 그런데 자기 경로 안에서 FL를 켜거나, 계약
schema를 빼거나, 원자료·비밀 파일을 새 경로에 force-add하는 변경은 diff만 보면
평범하다. 이 검사는 그런 상태를 직접 확인해 병합을 막는다.

1. FL 기본값: FLClientConfig 기본값과 런처의 FL_ENABLED가 꺼져 있다.
2. 계약 집합: docs/contracts.md의 계약 목록과 schema 파일이 같다.
3. 추적 파일(docs/design/data.md §6): `git ls-files`의 데이터·모델·비밀 파일은
   허용 위치에만 있고, 이름이 .env로 시작하는 파일은 없고, 5 MB를 넘는 파일이 없다.

판정은 종료 코드 0과 마지막 줄
`POLICY OK: fl=<n> contracts=<n> failures=0`의 동시 충족이다.
"""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
from typing import List, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACTS_DOC = REPO_ROOT / "docs/contracts.md"
RUN_LOCAL = REPO_ROOT / "commerce/deploy/run_local.py"
SCHEMA_DIR = REPO_ROOT / "commerce/packages/contracts/schemas"

# --- 1. FL은 기본적으로 꺼져 있어야 한다 --------------------------------------

def _check_fl_defaults(fail) -> int:
    from commerce.packages.fl_client.lifecycle import FLClientConfig

    checked = 0
    default = FLClientConfig()
    checked += 1
    if default.enabled is not False:
        fail("commerce/packages/fl_client/lifecycle.py",
             "FLClientConfig 기본값이 enabled=True다. FL 전송은 아직 구현·검증되지 않았다")
    checked += 1
    if default.mode != "protected":
        fail("commerce/packages/fl_client/lifecycle.py",
             "FLClientConfig 기본 mode가 protected가 아니다: %r" % default.mode)

    # 런처가 판매자에게 넘기는 FL_ENABLED 기본값.
    tree = ast.parse(RUN_LOCAL.read_text(encoding="utf-8"))
    launcher_values = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and isinstance(key.value, str)
                        and key.value.startswith("FL_") and isinstance(value, ast.Constant)):
                    launcher_values[key.value] = value.value
    checked += 1
    if launcher_values.get("FL_ENABLED") != "false":
        fail("commerce/deploy/run_local.py",
             "런처가 FL_ENABLED=%r로 기동한다. 로컬 실행은 FL를 켜지 않는다"
             % launcher_values.get("FL_ENABLED"))
    return checked


# --- 2. 계약이 조용히 사라지지 않아야 한다 ------------------------------------

def _check_contract_set(fail) -> int:
    text = CONTRACTS_DOC.read_text(encoding="utf-8")
    listed = set(re.findall(r"\b([a-z_]+\.v\d+)\b", text))
    on_disk = {p.name[: -len(".schema.json")] for p in SCHEMA_DIR.glob("*.schema.json")}
    for name in sorted(listed - on_disk):
        fail(str(CONTRACTS_DOC.relative_to(REPO_ROOT)),
             "문서에 있는 계약의 schema 파일이 없다: %s" % name)
    for name in sorted(on_disk - listed):
        fail(str(CONTRACTS_DOC.relative_to(REPO_ROOT)),
             "schema는 있는데 계약 목록에 없다: %s" % name)
    return len(listed | on_disk)


# --- 3. Git이 추적하는 데이터·모델·비밀 파일 ---------------------------------
# .gitignore는 force-add와 새 경로를 막지 못한다. 그래서 실제로 추적되는 파일을 본다.

# 원자료·전처리 결과·DB·모델·압축·키가 쓰는 확장자.
RESTRICTED_SUFFIXES = frozenset({
    ".csv", ".tsv", ".json", ".jsonl", ".parquet", ".pkl", ".feather",
    ".npy", ".npz", ".pt", ".pth", ".safetensors",
    ".sqlite", ".sqlite3", ".db", ".rds", ".rda", ".zip", ".pem", ".key",
})
# 위 파일을 둘 수 있는 곳. 계약 schema·fixture, 직접 만든 합성 fixture, 공개한
# roster, 기존 합성 데이터, 학습된 모델 release 묶음(D0028).
ALLOWED_PREFIXES = (
    "commerce/packages/contracts/schemas/",
    "commerce/packages/contracts/fixtures/",
    "commerce/packages/data_adapters/rosters/",
    "fedcommerce/data/synthetic/",
    "commerce/models/releases/",
)
# 자기 소유 경로의 tests/fixtures/ 아래 합성 fixture(data.md §6).
ALLOWED_PART = "/tests/fixtures/"
MAX_FILE_BYTES = 5 * 1024 * 1024


def _git_tracked(root: pathlib.Path) -> List[str]:
    """index에 있는 경로(커밋 전에 add한 파일 포함). -z라 한글 경로도 그대로 받는다."""
    out = subprocess.run(["git", "ls-files", "-z"], cwd=str(root), capture_output=True, check=True)
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def _is_secret_name(name: str) -> bool:
    return name.lower().startswith(".env")


def _is_restricted(name: str) -> bool:
    return pathlib.PurePosixPath(name.lower()).suffix in RESTRICTED_SUFFIXES


def _in_allowed_place(path: str) -> bool:
    return path.startswith(ALLOWED_PREFIXES) or ALLOWED_PART in "/" + path


def _check_tracked_files(fail, root: pathlib.Path = REPO_ROOT) -> int:
    try:
        paths = _git_tracked(root)
    except (OSError, subprocess.CalledProcessError) as exc:
        fail("git ls-files", "추적 파일 목록을 읽지 못했다. git 저장소에서 실행한다: %s" % exc)
        return 0
    checked = 0
    for path in paths:
        checked += 1
        name = path.rsplit("/", 1)[-1]
        if _is_secret_name(name):
            fail(path, "비밀값 파일(.env*)은 Git에 두지 않는다(docs/design/data.md §6)")
        elif _is_restricted(name) and not _in_allowed_place(path):
            fail(path, "데이터·모델·비밀 파일은 허용 위치에만 둔다(docs/design/data.md §6)")
        try:
            size = (root / path).lstat().st_size
        except OSError:  # 작업 트리에서 지웠지만 아직 index에 있는 파일
            continue
        if size > MAX_FILE_BYTES:
            fail(path, "파일이 5 MB를 넘는다: %d bytes" % size)
    return checked


# --- 진입점 -------------------------------------------------------------------

def run(verbose: bool = False) -> int:
    failures: List[Tuple[str, str]] = []

    def fail(where: str, detail: str) -> None:
        failures.append((where, detail))

    fl = _check_fl_defaults(fail)
    contracts = _check_contract_set(fail)
    tracked = _check_tracked_files(fail)

    print("정책 검사: FL 기본값 %d·계약 집합 %d·추적 파일 %d, 실패 %d건."
          % (fl, contracts, tracked, len(failures)))
    if failures:
        for where, detail in failures:
            print("  %-44s %s" % (where, detail))
        print("이 변경은 병합하지 않는다. 담당자가 위 항목을 고친다. 정책 자체를 바꿔야 할 때만 사람이 결정한다.")
        return 1
    print("POLICY OK: fl=%d contracts=%d failures=0" % (fl, contracts))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
