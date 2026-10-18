# -*- coding: utf-8 -*-
"""경로 규칙이나 검토로는 놓치기 쉬운 위험 신호 검사.

    python -m commerce.tools.gate policy

사람과 AI의 검토는 diff를 읽는다. 그런데 자기 경로 안에서 FL를 켜거나, 계약
schema를 빼거나, 원자료·비밀 파일을 새 경로에 force-add하는 변경은 diff만 보면
평범하다. 이 검사는 그런 상태를 직접 확인해 병합을 막는다.

1. FL 기본값: FLClientConfig 기본값과 런처의 FL_ENABLED가 꺼져 있다.
2. 계약 집합: docs/contracts.md의 계약 목록과 schema 파일이 같다.
3. 추적 파일(docs/design/data.md §6): `git ls-files`의 데이터·모델·비밀 파일은
   허용 위치에만 있고, 비밀값 파일(.env*, 키·인증 파일)은 없고, 5 MB를 넘는 파일이
   없다. 모델 release는 `commerce/models/releases/<model_version>/`의 네 파일만 된다.
4. 이력: CI에서는 검사 범위의 커밋이 더한 파일도 3과 같은 규칙으로 본다. 나중에
   지운 파일도 이력에 남아 병합되면 main(과 GitHub 미러)으로 가기 때문이다.
   - MR 파이프라인: `CI_MERGE_REQUEST_DIFF_BASE_SHA..HEAD`
   - main push: `CI_COMMIT_BEFORE_SHA..HEAD`(0으로만 된 값이면 건너뛴다)
   범위 안의 커밋이 추가한 경로에 위치·비밀 이름 규칙을, 추가·수정한 파일 내용에
   5 MB 규칙을 적용한다. 두 변수가 없으면(로컬 실행) 한 줄로 알리고 건너뛴다. 로컬에서
   돌려 보려면 변수를 직접 준다. 예(PowerShell):
   `$env:CI_MERGE_REQUEST_DIFF_BASE_SHA = git merge-base origin/main HEAD`

판정은 종료 코드 0과 마지막 줄
`POLICY OK: fl=<n> contracts=<n> failures=0`의 동시 충족이다.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import subprocess
from typing import Callable, Collection, Dict, List, Mapping, Optional, Tuple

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
    return checked + _check_fl_enablers(fail)


# --- 1b. FL을 켜는 코드는 합성 시연 실행기 한 곳뿐이다 (D0025, OQ16) ---------------

FL_DEMO = REPO_ROOT / "commerce/deploy/fl_demo.py"


def _is_test(path: pathlib.Path, root: pathlib.Path = REPO_ROOT) -> bool:
    """A test file inside the repository; folders above the repository do not count."""
    return "tests" in path.relative_to(root).parts or path.name.startswith("test_")


def _check_fl_enablers(fail, root: pathlib.Path = REPO_ROOT) -> int:
    """FLClientConfig에 상수 enabled=True나 synthetic_attestation을 넘기는 곳은 fl_demo.py뿐이다.

    synthetic_plaintext는 확인 파일(synthetic_attestation)이 있어야만 학습·제출한다. 그래서 그
    인자를 넘기는 곳이 FL을 실제로 켜는 곳이다. 설치 전용(install_only)은 제출하지 않지만
    coordinator에 접속하므로 같은 규칙으로 묶는다. 거기서는 mode가 상수 "synthetic_plaintext"이거나
    "protected"(D0026 보호 시연, 판매자 5곳)여야 한다. 두 모드 모두 확인 파일이 있어야 학습한다.
    판매자 앱의 환경변수 경로(FL_ENABLED)는 확인 파일을 넘기지 않으므로 켜도 시작이 거부된다.

    D0030: 실데이터 보호 라운드는 real_data 인자로 켠다. real_data를 넘기는 곳은 fl_demo.py 밖이어야
    하고(시연은 생성 입력만), mode가 상수 "protected"여야 하며, 확인 파일을 함께 넘기지 않는다.
    평문 모드에는 실데이터가 가지 않는다(D0020).

    게이트는 키워드 인자만 읽으므로 **인자 호출은 어디서든 실패로 본다. 별칭이나
    dataclasses.replace로 우회해 평문 mode에 real_data가 붙어도 client가 학습 전에 거부한다.
    """
    checked = 0
    fl_demo = root / FL_DEMO.relative_to(REPO_ROOT)
    for path in sorted((root / "commerce").rglob("*.py")):
        if _is_test(path, root):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None))
                    == "FLClientConfig"):
                continue
            keywords = {k.arg: k.value for k in node.keywords if k.arg}
            where = "%s:%d" % (path.relative_to(root).as_posix(), node.lineno)
            if any(k.arg is None for k in node.keywords):
                checked += 1
                fail(where, "FLClientConfig에 **인자를 넘기면 무엇을 켜는지 게이트가 볼 수 없다. 키워드로 쓴다"
                            "(D0025, D0030)")
                continue
            mode = keywords.get("mode")
            if "real_data" in keywords:
                checked += 1
                if path == fl_demo:
                    fail(where, "fl_demo.py는 생성 입력만 쓴다. real_data는 판매자 앱에서 켠다(D0030)")
                elif not (isinstance(mode, ast.Constant) and mode.value == "protected"
                          and "synthetic_attestation" not in keywords):
                    fail(where, "real_data를 넘기는 FLClientConfig는 상수 mode=\"protected\"이고 "
                                "synthetic_attestation을 함께 넘기지 않는다(D0020, D0030)")
                continue
            enabled = keywords.get("enabled")
            install_only = keywords.get("install_only")
            turns_on = ("synthetic_attestation" in keywords
                        or (isinstance(enabled, ast.Constant) and enabled.value is True)
                        or (isinstance(install_only, ast.Constant) and install_only.value is True))
            if not turns_on:
                continue
            checked += 1
            if path != fl_demo:
                fail(where, "FL을 켜는 FLClientConfig는 commerce/deploy/fl_demo.py에만 둔다(D0025)")
            elif not (isinstance(mode, ast.Constant) and mode.value in ("synthetic_plaintext", "protected")
                      and ("synthetic_attestation" in keywords or "install_only" in keywords)):
                fail(where, "fl_demo.py의 FLClientConfig는 상수 mode(\"synthetic_plaintext\" 또는 \"protected\")와 "
                            "synthetic_attestation(또는 설치 전용 install_only)을 함께 쓴다")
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

# 원자료·전처리 결과·표·DB·모델·압축·키가 쓰는 확장자.
RESTRICTED_SUFFIXES = frozenset({
    ".csv", ".tsv", ".json", ".jsonl", ".parquet", ".pkl", ".feather", ".arrow",
    ".xlsx", ".xls",
    ".npy", ".npz", ".pt", ".pth", ".safetensors", ".ckpt", ".bin", ".onnx", ".joblib",
    ".h5", ".hdf5",
    ".sqlite", ".sqlite3", ".db", ".rds", ".rda", ".rdata",
    ".zip", ".gz", ".bz2", ".xz", ".7z", ".tar", ".tgz",
    ".pem", ".key", ".p12", ".pfx",
})
# 위 파일을 둘 수 있는 곳. 계약 schema·fixture, 직접 만든 합성 fixture, 공개한
# roster, 기존 합성 데이터.
ALLOWED_PREFIXES = (
    "commerce/packages/contracts/schemas/",
    "commerce/packages/contracts/fixtures/",
    "commerce/packages/data_adapters/rosters/",
    "fedcommerce/data/synthetic/",
)
# 자기 소유 경로의 tests/fixtures/ 아래 합성 fixture(data.md §6).
ALLOWED_PART = "/tests/fixtures/"
# 학습된 모델 release 묶음(D0028). `releases/<model_version>/` 바로 아래의 이 네
# 이름만 된다(*.pt, 평가 csv, 하위 폴더는 실패). releases/의 README.md와
# SHA256SUMS.txt는 제한 확장자가 아니어서 이 규칙과 상관없다.
RELEASE_FILE = re.compile(
    r"^commerce/models/releases/[^/]+/((release|manifest|provenance)\.json|weights\.npz)$")
# 어디에도 둘 수 없는 비밀값 파일 이름(소문자로 비교). `.env`로 시작하는 이름도
# 같다. 값 없이 변수 이름만 적는 `.env.example`만 예외다.
SECRET_NAMES = frozenset({"id_rsa", "id_ed25519", ".netrc", ".pypirc", ".npmrc", "credentials"})
ENV_EXAMPLE = ".env.example"
MAX_FILE_BYTES = 5 * 1024 * 1024

Fail = Callable[[str, str], None]


def _git(root: pathlib.Path, *args: str, stdin: Optional[bytes] = None) -> bytes:
    out = subprocess.run(["git", *args], cwd=str(root), input=stdin, capture_output=True, check=True)
    return out.stdout


def _git_tracked(root: pathlib.Path) -> List[str]:
    """index에 있는 경로(커밋 전에 add한 파일 포함). -z라 한글 경로도 그대로 받는다."""
    return [p for p in _git(root, "ls-files", "-z").decode("utf-8").split("\0") if p]


def _is_secret_name(name: str) -> bool:
    lower = name.lower()
    if lower == ENV_EXAMPLE:
        return False
    return lower.startswith(".env") or lower in SECRET_NAMES


def _is_restricted(name: str) -> bool:
    return pathlib.PurePosixPath(name.lower()).suffix in RESTRICTED_SUFFIXES


def _in_allowed_place(path: str) -> bool:
    # Under releases only the four bundle files count, even in a tests/fixtures folder there.
    if path.startswith("commerce/models/releases/"):
        return RELEASE_FILE.match(path) is not None
    return path.startswith(ALLOWED_PREFIXES) or ALLOWED_PART in "/" + path


def _path_problem(path: str) -> Optional[str]:
    """경로 이름만 보고 정하는 규칙(위치·비밀 이름). 문제가 없으면 None."""
    name = path.rsplit("/", 1)[-1]
    if _is_secret_name(name):
        return "비밀값 파일(.env*, 키·인증 파일)은 Git에 두지 않는다(docs/design/data.md §6)"
    if _is_restricted(name) and not _in_allowed_place(path):
        return "데이터·모델·비밀 파일은 허용 위치에만 둔다(docs/design/data.md §6)"
    return None


def _check_tracked_files(fail: Fail, root: pathlib.Path = REPO_ROOT) -> int:
    try:
        paths = _git_tracked(root)
    except (OSError, subprocess.CalledProcessError) as exc:
        fail("git ls-files", "추적 파일 목록을 읽지 못했다. git 저장소에서 실행한다: %s" % exc)
        return 0
    # 크기는 Git이 저장한 blob 크기다(작업 트리의 CRLF 변환과 상관없이 runner와 같은 값).
    sizes = _index_sizes(root)
    checked = 0
    for path in paths:
        checked += 1
        problem = _path_problem(path)
        if problem:
            fail(path, problem)
        size = sizes.get(path)
        if size is not None and size > MAX_FILE_BYTES:
            fail(path, "파일이 5 MB를 넘는다: %d bytes" % size)
    return checked


def _index_sizes(root: pathlib.Path) -> Dict[str, int]:
    """index에 있는 경로마다 그 blob의 크기."""
    blob_of = {}
    for entry in _git(root, "ls-files", "-s", "-z").decode("utf-8").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)  # mode sha stage\tpath
        fields = meta.split()
        if len(fields) == 3 and fields[0] != "160000":  # 서브모듈은 파일이 아니다
            blob_of[path] = fields[1]
    sizes = _blob_sizes(root, set(blob_of.values()))
    return {path: sizes[blob] for path, blob in blob_of.items() if blob in sizes}


# --- 4. 검사 범위의 커밋이 더한 파일 -----------------------------------------
# 3은 지금 남은 파일만 본다. 커밋했다가 지운 원자료·비밀도 이력에 남으므로 범위 안의
# 커밋을 하나씩 본다. 병합 커밋은 첫 부모와 비교해 본다(--diff-merges=first-parent):
# main을 합치면서 손으로 더한 파일도 잡는다. main에서 온 파일은 main의 검사를 이미
# 거쳤으므로 다시 봐도 통과한다.

ZERO_SHA = re.compile(r"^0+$")
HISTORY_SKIPPED = "이력 검사: CI_MERGE_REQUEST_DIFF_BASE_SHA·CI_COMMIT_BEFORE_SHA가 없어 건너뛴다(로컬 실행 또는 첫 push)."


def _history_base(env: Mapping[str, str]) -> Optional[Tuple[str, str]]:
    """(기준 커밋, 변수 이름). MR 파이프라인이 먼저다. 범위를 정할 수 없으면 None."""
    base = env.get("CI_MERGE_REQUEST_DIFF_BASE_SHA", "").strip()
    if base:
        return base, "CI_MERGE_REQUEST_DIFF_BASE_SHA"
    before = env.get("CI_COMMIT_BEFORE_SHA", "").strip()
    if before and not ZERO_SHA.match(before):
        return before, "CI_COMMIT_BEFORE_SHA"
    return None


def _changes_in_range(root: pathlib.Path, base: str) -> List[Tuple[str, str, str]]:
    """base..HEAD의 커밋마다 추가(A)·수정(M)된 (상태, blob, 경로).

    --no-renames: 이름 바꾸기도 새 경로의 추가로 본다(notes.txt → rows.csv를 놓치지 않게).
    """
    raw = _git(root, "log", "--no-renames", "--diff-merges=first-parent", "--diff-filter=AM", "--raw",
               "--no-abbrev", "--format=", "-z", "%s..HEAD" % base).decode("utf-8")
    changes = []
    tokens = raw.split("\0")
    i = 0
    while i < len(tokens):
        # 커밋 사이의 줄바꿈이나 설정(log.showSignature 등)이 더한 줄은 버리고 마지막 줄만 본다.
        meta = tokens[i].rsplit("\n", 1)[-1]
        i += 1
        if not meta.startswith(":"):
            continue
        fields = meta[1:].split()  # srcmode dstmode srcsha dstsha status
        path = tokens[i] if i < len(tokens) else ""
        i += 1
        if len(fields) == 5 and path and fields[1] != "160000":  # 서브모듈은 파일이 아니다
            changes.append((fields[4], fields[3], path))
    return changes


def _blob_sizes(root: pathlib.Path, blobs: Collection[str]) -> Dict[str, int]:
    if not blobs:
        return {}
    out = _git(root, "cat-file", "--batch-check=%(objectname) %(objectsize)",
               stdin="".join(b + "\n" for b in blobs).encode("ascii")).decode("ascii")
    sizes = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            sizes[parts[0]] = int(parts[1])
    return sizes


def _check_history(fail: Fail, root: pathlib.Path = REPO_ROOT,
                   env: Optional[Mapping[str, str]] = None,
                   already: Collection[str] = ()) -> Optional[int]:
    """검사한 경로 수. 범위를 정할 수 없어 건너뛰면 None.

    already: 3에서 이미 실패로 적은 경로. 같은 실패를 두 번 적지 않는다.
    """
    found = _history_base(os.environ if env is None else env)
    if found is None:
        print(HISTORY_SKIPPED)
        return None
    base, variable = found
    try:
        changes = _changes_in_range(root, base)
        sizes = _blob_sizes(root, {blob for _, blob, _ in changes})
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        fail("git log %s..HEAD" % base[:12],
             "%s 범위의 이력을 읽지 못했다. 전체 이력(GIT_DEPTH 0)으로 받았는지 확인한다: %s %s"
             % (variable, exc, detail.decode("utf-8", "replace").strip()))
        return 0
    paths = set()
    biggest: Dict[str, int] = {}
    for status, blob, path in changes:
        paths.add(path)
        size = sizes.get(blob, 0)
        if size > biggest.get(path, -1):
            biggest[path] = size
    added = {path for status, _, path in changes if status == "A"}
    for path in sorted(added - set(already)):
        problem = _path_problem(path)
        if problem:
            fail(path, "%s 범위의 커밋이 더했다(지웠어도 이력에 남는다). %s" % (variable, problem))
    for path in sorted(paths - set(already)):
        if biggest[path] > MAX_FILE_BYTES:
            fail(path, "%s 범위의 커밋에 5 MB를 넘는 내용이 있다(지웠어도 이력에 남는다): %d bytes"
                 % (variable, biggest[path]))
    return len(paths)


# --- 진입점 -------------------------------------------------------------------

def run(verbose: bool = False) -> int:
    failures: List[Tuple[str, str]] = []

    def fail(where: str, detail: str) -> None:
        failures.append((where, detail))

    fl = _check_fl_defaults(fail)
    contracts = _check_contract_set(fail)
    tracked = _check_tracked_files(fail)
    history = _check_history(fail, already={where for where, _ in failures})

    print("정책 검사: FL 기본값 %d·계약 집합 %d·추적 파일 %d·이력 %s, 실패 %d건."
          % (fl, contracts, tracked, "건너뜀" if history is None else "%d" % history, len(failures)))
    if failures:
        for where, detail in failures:
            print("  %-44s %s" % (where, detail))
        print("이 변경은 병합하지 않는다. 담당자가 위 항목을 고친다. 정책 자체를 바꿔야 할 때만 사람이 결정한다.")
        return 1
    print("POLICY OK: fl=%d contracts=%d failures=0" % (fl, contracts))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
