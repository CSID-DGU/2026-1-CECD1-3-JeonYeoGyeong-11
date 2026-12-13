"""Synthetic FL demo: the one place that turns FL on (D0025, OQ16).

    python -m commerce.deploy.fl_demo --rounds 2            # CI-sized model, no encoder needed
    python -m commerce.deploy.fl_demo --rounds 2 --keep     # stay up afterwards (Ctrl+C to stop)
    python -m commerce.deploy.fl_demo --rounds 2 --rehearse # whole-flow checks over A's screens and routes
    python -m commerce.deploy.fl_demo --encoder-dir <frozen_text> --release-dir <release>  # real model
    python -m commerce.deploy.fl_demo --variant kiosk_cart --encoder-dir <frozen_text> --release-dir <release>  # model G
    python -m commerce.deploy.fl_demo --mode protected --rounds 2 --rehearse  # D0026 masking, five sellers
    python -m commerce.deploy.fl_demo --platform-stores 6 --rehearse  # A's six stores (#49) train and serve

run_local keeps FL off. This runner builds a fresh demo root (commerce/deploy/var/fl_demo/<time>/,
Git-ignored), fills each seller's feature store from B's deterministic g3 scenario, writes a
synthetic input attestation per seller (ids.snapshot_digest of exactly what was generated),
imports base-0, issues seller tokens, serves the coordinator in this process and starts one
merchant app per seller (A's create_app) with FL_MODE=synthetic_plaintext. It then opens a fixed
number of rounds over the cohort; the fourth seller is not in the cohort and only installs the
new base (install_only). With --rehearse that seller is filled through A's demo seed instead and
the run ends with HTTP checks of the whole flow (see commerce/deploy/README.md). Every seller's FL client refuses to submit if its snapshot no longer matches the
attestation, for instance after a live order. Generated synthetic input only.

--mode protected runs the same flow with FL_MODE=protected (D0026): the cohort grows to five
(two more sellers from the same generator, the protocol's minimum) and every round is pairwise
masked, so the coordinator only sees the sum. The attestation is still required: protected FL on
real data is the last G4 step.

With --platform-stores N the sellers are merchant-1..N filled with A's platform dataset through
A's own code (orders.sqlite, then A's outbox into B), so the stores on A's screens are the ones
that train; merchant-1..N-1 are the cohort and the last store only installs. The attestation is
computed from A's export of the same history (generator commerce.services.merchant_api.platform_dataset).
N is 4 to 6: every round needs a cohort of three (MIN_SYNTHETIC_CLIENTS, and D0029 for protected).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
PORT_BASE = 8150  # apart from run_local's 8000/8200 so both can run; --port-base moves it


@dataclass(frozen=True)
class Ports:
    """Every port of one demo from one base: seller i on base + i, A's central app on base + 99
    and the coordinator on base + 100. Two demos with bases 100 or more apart never collide."""
    base: int = PORT_BASE

    @property
    def coordinator(self) -> int:
        return self.base + 100

    @property
    def central(self) -> int:
        return self.base + 99

    def merchant(self, i: int) -> int:
        return self.base + i
GENERATOR = "commerce.packages.recommender.scenario.g3"
PLATFORM_GENERATOR = "commerce.services.merchant_api.platform_dataset"
MODES = ("synthetic_plaintext", "protected")
PROTECTED_EXTRA = ("g3-seller-d", "g3-seller-e")  # five, so the demo also has a cohort a retry would take (D0029)
DECLINED = "FL client declined round: input differs from its attestation"  # fl_client.lifecycle's warning


def _scenario(mode: str):
    """B's g3 scenario; for protected rounds two more grocery sellers from the same generator."""
    from commerce.packages.recommender import scenario as sc
    data = sc.scenario()
    if mode == "protected":
        for k, seller in enumerate(PROTECTED_EXTRA, start=len(sc.COHORT)):
            data.sellers[seller] = sc._seller(seller, sc.GROCERY, "식품", "%s-item" % seller.rsplit("-", 1)[1],
                                              customers=30, visits=7, seed=10 + k, with_new_item=True)
    return data


def _cohort(mode: str) -> tuple[str, ...]:
    from commerce.packages.recommender import scenario as sc
    return sc.COHORT + (PROTECTED_EXTRA if mode == "protected" else ())


@dataclass(frozen=True)
class Inputs:
    """Who takes part and how each store is filled.

    g3 (default): B's scenario (_scenario), cohort _cohort(mode), g3-seller-new outside it.
    platform: A's platform dataset (#49), merchant-1..N written through A's own code into each
    seller's orders.sqlite; the last store is outside the cohort (A made it the new-seller case).
    """
    sellers: tuple[str, ...]
    cohort: tuple[str, ...]
    storefront: str
    platform_stores: int = 0
    scenario: object = None  # B's g3 scenario; None for the platform dataset

    @property
    def platform(self) -> bool:
        return self.platform_stores > 0


def inputs(mode: str = "synthetic_plaintext", platform_stores: int = 0) -> Inputs:
    if platform_stores:
        sellers = tuple("merchant-%d" % i for i in range(1, platform_stores + 1))
        return Inputs(sellers, sellers[:-1], sellers[-1], platform_stores)
    from commerce.packages.recommender import scenario as sc
    data = _scenario(mode)
    return Inputs(tuple(data.sellers), _cohort(mode), sc.NEW_SELLER, scenario=data)


def _expected_digest(seller) -> str:
    from commerce.packages.contracts import ids
    return ids.snapshot_digest([event["purchase_event_id"] for event in seller.events],
                               {item["item_id_local"]: item for item in seller.catalog})


def _runtime_factory(tiny: bool, encoder_dir: str | None):
    from commerce.packages.recommender import scenario as sc
    from commerce.packages.recommender.seller_runtime import SellerRuntime
    if tiny:
        text = sc.FakeText()
        return lambda seller_id, features, models: SellerRuntime(seller_id, features, models, text=text,
                                                                 architectures=sc.TINY_ARCHITECTURES)
    return lambda seller_id, features, models: SellerRuntime(seller_id, features, models,
                                                             encoder_dir=encoder_dir, warm=True)


def _paths(root: Path, seller_id: str) -> tuple[Path, Path, Path]:
    folder = root / seller_id
    return folder / "features.sqlite", folder / "models", folder / "synthetic_attestation.json"


def _seed_storefront(root: Path, seller_id: str) -> None:
    """The seller outside the cohort is filled through A's own path (orders.sqlite + outbox).

    A's demo seed writes accounts, products and past orders into orders.sqlite; the merchant
    app delivers that outbox to B at start, so the A/B pair stays consistent (interfaces.md §2).
    This seller never trains, so it needs no attestation; it only installs released models.
    """
    features, _models, _ = _paths(root, seller_id)
    features.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MERCHANT_ID=seller_id, FEATURE_DB_PATH=str(features))
    env.pop("MERCHANT_DB_PATH", None)  # orders.sqlite next to features.sqlite, as the merchant app expects
    subprocess.run([sys.executable, "-m", "commerce.services.merchant_api.seed_demo_data", "--bulk", "20"],
                   cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)


def _platform_input(conn, seller_id: str):
    """A's export of one platform store, as B's SellerInput (what the attestation hashes)."""
    from commerce.packages.recommender import scenario as sc
    from commerce.services.merchant_api import platform_dataset as pd
    data = pd.export_seller_input(conn, seller_id)
    return sc.SellerInput(data["seller_id"], tuple(data["catalog"]), tuple(data["events"]), tuple(data["customers"]))


def _generated_platform_input(seller_id: str, index: int):
    """What A's generator alone writes for this store, seeded into a throwaway DB.

    The attestation hashes this, not the store's own DB: re-reading the store would only show that
    B holds what the store holds, not that the store holds the generator's output (as the g3 path
    hashes the generated scenario itself).
    """
    from commerce.services.merchant_api import orders_db, platform_dataset as pd

    with tempfile.TemporaryDirectory(prefix="fl-demo-generated-") as folder:
        conn = orders_db.connect(Path(folder) / "orders.sqlite")
        try:
            pd.seed_store(conn, seller_id, pd.store_index(index))
            return _platform_input(conn, seller_id)
        finally:
            conn.close()


def _fill_platform_store(root: Path, seller_id: str, index: int, runtime):
    """Fill one store with A's platform dataset through A's own code; return what B now holds.

    A's generator writes accounts, catalog, orders and the rest into the seller's orders.sqlite
    (next to features.sqlite, where the merchant app looks). A's outbox delivery then hands the
    catalog and purchase events to B's runtime, as the app does at start (interfaces.md §2). The
    returned SellerInput is A's export of the same history.
    """
    from commerce.services.merchant_api import orders_db, orders_service, platform_dataset as pd

    conn = orders_db.connect(root / seller_id / "orders.sqlite")
    try:
        pd.seed_store(conn, seller_id, pd.store_index(index))
        orders_service.deliver_all_pending(conn, seller_id=seller_id, runtime=runtime)
        return _platform_input(conn, seller_id)
    finally:
        conn.close()


def prepare(root: Path, *, tiny: bool, encoder_dir: str | None, release_dir: str | None, variant: str,
            storefront_from_a: bool = False, source: Inputs | None = None) -> dict:
    """Fresh stores, attestations for the cohort, base-0 and tokens. Returns the seller plan.

    g3: cohort sellers get B's deterministic scenario and an attestation. The seller outside
    the cohort is install-only; with storefront_from_a it is filled through A's demo seed
    so A's screens have products, accounts and orders (rehearsal).
    platform: every store is filled with A's platform dataset (_fill_platform_store), so the
    stores on A's screens are the ones that train.
    """
    from commerce.packages.fl_client.attestation import write_attestation
    from commerce.packages.recommender import scenario as sc
    from commerce.packages.recommender.serving import load_bundle
    from commerce.services.fl_coordinator import auth
    from commerce.services.fl_coordinator.round_core import ModelRegistry

    if root.exists() and any(root.iterdir()):
        raise SystemExit("demo root must be new or empty: %s" % root)  # never reuse an existing store
    source = source or inputs()
    make = _runtime_factory(tiny, encoder_dir)
    plan, manifest, tensors = {}, None, None
    for index, seller_id in enumerate(source.sellers, start=1):
        in_cohort = seller_id in source.cohort
        plan[seller_id] = {"in_cohort": in_cohort}
        if not in_cohort and storefront_from_a and not source.platform:
            _seed_storefront(root, seller_id)
            continue
        features, models, attest = _paths(root, seller_id)
        features.parent.mkdir(parents=True, exist_ok=True)
        runtime = make(seller_id, features, models)
        try:
            if source.platform:
                seller = _fill_platform_store(root, seller_id, index, runtime)
            else:
                seller = source.scenario.sellers[seller_id]
                sc.load_seller(runtime, seller)
            if in_cohort:
                expected = _expected_digest(_generated_platform_input(seller_id, index) if source.platform
                                            else seller)
                if not hasattr(runtime, "snapshot_digest"):
                    raise SystemExit("B's runtime has no snapshot_digest (D0025); the demo cannot attest its input")
                if runtime.snapshot_digest(runtime.get_local_data_ref()) != expected:
                    raise SystemExit("seller %s: the store does not hold exactly the generated input" % seller_id)
                write_attestation(attest, seller_id, expected, PLATFORM_GENERATOR if source.platform else GENERATOR)
            if manifest is None:
                if release_dir:
                    _release, manifest, tensors = load_bundle(release_dir)
                else:
                    manifest, tensors = sc.random_init_release(runtime, variant)
        finally:
            closer = getattr(runtime, "close", None)
            if closer is not None:
                closer()
    registry = root / "fl" / variant / "registry"
    ModelRegistry(registry).register("base-0", manifest, tensors, provenance={
        "source": "import", "kind": "trained" if release_dir else "random_init", "note": "fl_demo base-0"})
    for seller_id in plan:
        plan[seller_id]["token"] = auth.issue(root / "fl" / variant / "auth.json", seller_id)
    return plan


def _tamper(root: Path, seller_id: str, tiny: bool, encoder_dir: str | None, source: Inputs) -> None:
    """Show the OQ17 guard: one purchase the generator did not write, as a live order would be."""
    from commerce.packages.recommender import scenario as sc
    if source.platform:
        from commerce.services.merchant_api import orders_db
        conn = orders_db.connect(root / seller_id / "orders.sqlite")
        try:
            seller = _platform_input(conn, seller_id)
        finally:
            conn.close()
    else:
        seller = source.scenario.sellers[seller_id]
    features, models, _ = _paths(root, seller_id)
    runtime = _runtime_factory(tiny, encoder_dir)(seller_id, features, models)
    try:
        runtime.ingest_purchase_event(sc.new_item_purchase(seller_id, seller.customers[0],
                                                           seller.catalog[0]["item_id_local"]))
    finally:
        closer = getattr(runtime, "close", None)
        if closer is not None:
            closer()
    print("tampered: %s got one purchase outside its attestation" % seller_id, flush=True)


def _serve_coordinator(root: Path, variant: str, mode: str, port: int):
    import uvicorn
    from commerce.services.fl_coordinator.main import CoordinatorSettings, create_app
    base = root / "fl" / variant
    app = create_app(CoordinatorSettings(base / "registry", base / "auth.json", base / "rounds", mode=mode))
    # The central side's request log goes to a file in the demo root, so R9 can check it holds
    # no customer, order or purchase identifier (G4: nothing of a transaction stays central).
    log = logging.FileHandler(base / "coordinator.log", encoding="utf-8")
    log.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
    for name in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = [log], False
        logger.setLevel(logging.INFO)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_config=None, access_log=True))
    thread = threading.Thread(target=server.run, name="fl-demo-coordinator", daemon=True)
    thread.start()
    return app.state.coordinator, server, thread


def _wait_health(url: str, service: str, seconds: float = 120.0) -> None:
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + seconds
    while True:
        try:
            with opener.open(url + "/healthz", timeout=1.0) as response:
                if json.load(response).get("service") == service:
                    return
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("%s did not become healthy" % url)
        time.sleep(0.3)


def _temp_dir(folder: Path) -> Path:
    path = folder / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _temp_env(folder: Path) -> dict:
    temp = str(_temp_dir(folder))
    return dict(os.environ, TMP=temp, TEMP=temp, TMPDIR=temp)


def _current_base(root: Path, seller_id: str, variant: str) -> str | None:
    pointer = _paths(root, seller_id)[1] / "base" / variant / "CURRENT"  # working-agreement §3 layout
    return pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else None


def _wait_round(coordinator, round_id: str, deadline_seconds: float, processes: list, watch=None) -> str:
    """The round's final ledger state, or "stalled" if a seller process ended or it outlived its deadline.

    `watch()` runs on every poll while the round is open.
    """
    give_up = time.monotonic() + deadline_seconds + 30  # the coordinator discards at the deadline
    state = coordinator.round_state(round_id)
    while state == "open":
        if time.monotonic() > give_up or any(p.poll() is not None for p in processes):
            return "stalled"
        if watch is not None:
            watch()
        time.sleep(0.5)
        state = coordinator.round_state(round_id)
    return state


def _default_root() -> Path:
    """A new folder under var/fl_demo named by the start time; a second run in the same second
    (two demos at once, --port-base) gets <time>-2 and so on instead of sharing the first one's."""
    base = ROOT / "commerce/deploy/var/fl_demo"
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    n = 1
    while True:
        root = base / (stamp if n == 1 else "%s-%d" % (stamp, n))
        try:
            root.mkdir()  # atomic: only one run creates it
            return root
        except FileExistsError:
            n += 1


def run(args) -> int:
    from commerce.services.fl_coordinator.service import RoundSettings

    root = Path(args.root) if args.root else _default_root()
    tiny = not args.encoder_dir
    print("demo root: %s (%s model, %s)" % (root, "CI-sized" if tiny else "real", args.mode), flush=True)
    source = inputs(args.mode, args.platform_stores)
    plan = prepare(root, tiny=tiny, encoder_dir=args.encoder_dir, release_dir=args.release_dir, variant=args.variant,
                   storefront_from_a=args.rehearse, source=source)
    if args.tamper:
        _tamper(root, args.tamper, tiny, args.encoder_dir, source)
    # Temp files go under the demo root, central ones apart from each seller's, so R9 can read
    # what the central side left there.
    tempfile.tempdir = str(_temp_dir(root / "fl"))
    ports = Ports(args.port_base)
    coordinator, server, thread = _serve_coordinator(root, args.variant, args.mode, ports.coordinator)
    coordinator_url = "http://127.0.0.1:%d" % ports.coordinator
    central_url = "http://127.0.0.1:%d" % ports.central
    processes: list[subprocess.Popen] = []
    logs: list = []
    try:
        _wait_health(coordinator_url, "coordinator")
        central_env = dict(_temp_env(root / "central"), PYTHONUNBUFFERED="1")  # log lines reach the file at once
        log = open(root / "central" / "central.log", "ab")  # A's central app: requests and errors, for R9
        logs.append(log)
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "commerce.services.central_api.main:app", "--host", "127.0.0.1",
             "--port", str(ports.central)], cwd=ROOT, env=central_env, stdout=log,
            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        _wait_health(central_url, "central")
        for i, (seller_id, info) in enumerate(plan.items(), start=1):
            port = ports.merchant(i)
            command = [sys.executable, "-m", "commerce.deploy.fl_demo", "merchant", "--root", str(root),
                       "--seller", seller_id, "--port", str(port), "--coordinator", coordinator_url,
                       "--variant", args.variant, "--mode", args.mode]
            if args.encoder_dir:
                command += ["--encoder-dir", args.encoder_dir]
            if not info["in_cohort"]:
                command.append("--install-only")
            env = dict(_temp_env(root / seller_id), FL_DEMO_TOKEN=info["token"])  # not on the command line
            log_path = root / seller_id / "merchant.log"  # errors of this seller's app, for diagnosis
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(log_path, "ab")
            logs.append(log)
            processes.append(subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
            info["url"] = "http://127.0.0.1:%d" % port
        for info in plan.values():
            _wait_health(info["url"], "merchant")
            print("merchant up: %s" % info["url"], flush=True)
        settings = RoundSettings(local_steps=6, max_local_epochs=2, n_neg=8, batch_size=8, learning_rate=0.01,
                                 seed=0, deadline_seconds=args.deadline) if tiny else RoundSettings(
            local_steps=20, max_local_epochs=2, n_neg=20, batch_size=16, learning_rate=1e-3, seed=0,
            deadline_seconds=args.deadline)
        results = []
        for number in range(1, args.rounds + 1):
            config = coordinator.open_round(source.cohort, settings)
            print("round %d open: %s on %s" % (number, config["round_id"], config["model_version"]), flush=True)
            state = _wait_round(coordinator, config["round_id"], args.deadline, processes)
            results.append(state)
            if state == "stalled":
                print("round %d stalled: a seller process ended or the round outlived its deadline" % number,
                      flush=True)
                break
            entry = coordinator.ledger.get(config["round_id"])
            print("round %d %s%s" % (number, entry["state"], " -> " + entry["result_model_version"]
                                     if entry.get("result_model_version") else ""), flush=True)
            latest = coordinator.registry.latest()["model_version"]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and any(
                    _current_base(root, s, args.variant) != latest for s in plan):
                time.sleep(0.5)
            for seller_id in plan:
                print("  %s serves %s" % (seller_id, _current_base(root, seller_id, args.variant)), flush=True)
        ok = all(state == "aggregated" for state in results)
        print("FL DEMO %s: rounds=%s" % ("OK" if ok else "INCOMPLETE", ",".join(results)), flush=True)
        if args.rehearse:
            checks = rehearse(plan, root, coordinator, args.variant, settings, source, central_url, processes)
            failed = [name for name, passed, _ in checks if not passed]
            print("REHEARSAL %s: checks=%d failed=%s" % ("OK" if not failed else "FAILED", len(checks),
                                                          ",".join(failed) or "none"), flush=True)
            ok = ok and not failed
        if args.keep:
            print("merchant screens: %s (Ctrl+C to stop)" % ", ".join(i["url"] for i in plan.values()), flush=True)
            while all(p.poll() is None for p in processes):
                time.sleep(0.5)
        return 0 if ok else 1
    except KeyboardInterrupt:
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        server.should_exit = True
        thread.join(timeout=10)
        for log in logs:
            log.close()


def rehearse(plan: dict, root: Path, coordinator, variant: str, settings,
             source: Inputs, central_url: str, processes: list) -> list[tuple[str, bool, str]]:
    """Whole-flow checks over HTTP after the rounds (A screens + B runtime + C coordinator).

    The storefront is the seller outside the cohort, filled through A's demo seed. Every
    check prints PASS or FAIL; the last one shows the OQ17 guard by sending one catalog
    change through A's route to a cohort seller and opening another round.
    """
    import re
    import uuid
    import httpx
    from commerce.packages.contracts.errors import ContractError
    from commerce.services.merchant_api import seed_demo_data as seed

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append((name, bool(passed), detail))
        print("%s %s %s" % ("PASS" if passed else "FAIL", name, detail), flush=True)

    cohort, store = source.cohort, source.storefront
    url = plan[store]["url"]
    if source.platform:  # A's presenter login is a buyer and seller staff in every store
        from commerce.services.merchant_api import fulfillment, orders_db, platform_dataset as pd
        customer, password, staff_login = pd.MASTER_ID, pd.MASTER_PASSWORD, (pd.OWNER, pd.PASSWORD)
        conn = orders_db.connect(root / store / "orders.sqlite")
        try:
            stock = fulfillment.stock_levels(conn, store)  # the POS refuses a sold-out menu
            listed = [row for row in (orders_db.fetch_catalog_item(conn, store, item["item_id_local"])
                                      for item in _platform_input(conn, store).catalog)
                      if row and row["payload"]["listing_status"] == "active" and row["display_price_minor"] > 0
                      and stock.get(row["payload"]["item_id_local"]) != 0]
        finally:
            conn.close()
        item, price = listed[0]["payload"]["item_id_local"], listed[0]["display_price_minor"]
    else:
        customer, password = seed._CUSTOMERS[0][0], seed._DEMO_PASSWORD
        staff_login = (seed._SELLER_ACCOUNT["username"], seed._SELLER_ACCOUNT["password"])
        item, price = "sku-milk", 2500
    latest = coordinator.registry.latest()["model_version"]
    check("R1 storefront (outside the cohort) serves the latest FL base", _current_base(root, store, variant) == latest,
          str(_current_base(root, store, variant)))

    def home_state(client) -> tuple[int, bool, str]:
        page = client.get("/buyer/%s/" % store)
        badge = re.search(r'class="badge muted">([^<]+)<', page.text)
        ranked = page.status_code == 200 and "추천 상품" in page.text and "아직 모델 추천을 낼 수 없어" not in page.text
        return page.status_code, ranked, badge.group(1) if badge else "model ranking"

    with httpx.Client(base_url=url, timeout=60.0) as buyer:
        login = buyer.post("/buyer/%s/login" % store, data={"customer_id_local": customer, "password": password})
        check("R2 buyer login", login.status_code == 303, str(login.status_code))
        status, _ranked, shown = home_state(buyer)
        check("R3 buyer home answers before the order", status == 200, "%s, %s" % (status, shown))
        order = buyer.post("/sellers/%s/orders" % store, json={
            "customer_id_local": customer, "idempotency_key": "rehearsal-%s" % uuid.uuid4().hex,
            "items": [{"item_id_local": item, "quantity": 1, "unit_price_minor": price}], "currency": "KRW"})
        state, trail = (order.json() if order.status_code == 201 else {}), ["place:%d" % order.status_code]
        for action in ("accept", "complete"):
            if not state:
                break
            step = buyer.post("/sellers/%s/orders/%s/%s" % (store, state["order_id"], action),
                              json={"expected_status_version": state["status_version"]})
            trail.append("%s:%d" % (action, step.status_code))
            state = step.json() if step.status_code == 200 else {}
        check("R4 order placed, accepted and completed through A (B ingests it)", state.get("status") == "completed",
              " ".join(trail))
        started, ranked = time.monotonic(), variant == "kiosk_cart"  # model G ranks carts, not the buyer home
        while not ranked and time.monotonic() - started < 120:  # B folds the new purchase into its features
            status, ranked, shown = home_state(buyer)
            if not ranked:
                time.sleep(2)
        if variant != "kiosk_cart":
            check("R5 after the order the buyer home shows a model ranking (FL base)", ranked,
                  "%s, %s after %.0fs" % (status, shown, time.monotonic() - started))

    with httpx.Client(base_url=url, timeout=60.0) as staff:
        login = staff.post("/seller/%s/login" % store, data={"username": staff_login[0], "password": staff_login[1]})
        if variant == "kiosk_cart":  # D0038: the cart model answers on the POS and on the owner's page
            page = staff.get("/pos/%s/takeout" % store, follow_redirects=True)
            token = re.search(r'CSRF = "([^"]+)"', page.text)
            added = staff.post("/pos/%s/api/tickets/%s/lines" % (store, page.url.path.rsplit("/", 1)[-1]),
                               json={"item_id": item}, headers={"X-CSRF-Token": token.group(1) if token else ""})
            picks = added.json().get("recommend", {}) if added.status_code == 200 else {}
            check("R5 a POS cart gets model G's picks from the latest FL base",
                  picks.get("cart_mode") == "model" and picks.get("model") == latest
                  and any(m.get("ai") for m in picks.get("cart", [])),
                  "%s/%s, %s, %s, %d picks" % (page.status_code, added.status_code, picks.get("cart_mode"),
                                               picks.get("model"), sum(1 for m in picks.get("cart", []) if m.get("ai"))))
            today = staff.get("/seller/%s/today" % store)
            check("R6 the owner's page shows the cart model running on the latest FL base",
                  login.status_code == 303 and today.status_code == 200 and "돌아가는 중" in today.text
                  and latest in today.text, "%s/%s" % (login.status_code, today.status_code))
        else:
            compare = staff.get("/seller/%s/compare" % store, params={"customer_id_local": customer})
            arms = all(arm in compare.text for arm in ("T-G", "R-G", "T-P", "R-P"))
            check("R6 seller compare screen shows the four arms", login.status_code == 303
                  and compare.status_code == 200 and arms, "%s/%s" % (login.status_code, compare.status_code))

    cohort_seller = cohort[0]
    with httpx.Client(base_url=plan[cohort_seller]["url"], timeout=60.0) as api:
        changed = api.post("/sellers/%s/catalog-items" % cohort_seller, json={
            "item_id_local": "rehearsal-live-item", "title_text": "리허설 상품", "display_price_minor": 1000})
    guard = coordinator.open_round(cohort, settings)
    keyed: set[str] = set()

    def note_keys() -> None:  # a discarded protected round drops its keys, so look while it is open
        with coordinator._lock:  # the HTTP handlers add keys under the same lock
            keyed.update(getattr(coordinator._round, "_keys", {}))

    state = _wait_round(coordinator, guard["round_id"], settings.deadline_seconds, processes,
                        note_keys if coordinator.mode == "protected" else None)

    # A plaintext round: the others submitted and lost their round, the changed seller sent
    # nothing. A protected round stops earlier, at the keys: the changed seller checks its input
    # before it sends a key, so nobody gets the peers and no one submits. The coordinator keeps
    # no list of who sent a key (the ledger has no participant IDs); the rehearsal serves it in
    # this process, so it reads the open round's keys directly. Either way, a round that only ran out
    # of time would show a missing submission or key from one of the others too.
    def disposition(seller_id: str) -> str:
        try:
            return coordinator.result(seller_id, guard["round_id"])["disposition"]
        except ContractError as exc:
            return exc.code

    if coordinator.mode == "protected":
        outcome = {seller_id: "key" if seller_id in keyed else "no_key" for seller_id in cohort}
        declined = outcome[cohort_seller] == "no_key" and all(
            outcome[s] == "key" for s in cohort if s != cohort_seller)
    else:
        outcome = {seller_id: disposition(seller_id) for seller_id in cohort}
        declined = outcome[cohort_seller] == "NOT_FOUND" and all(
            outcome[s] == "round_discarded" for s in cohort if s != cohort_seller)
    # Sending nothing could also be a crash or a stuck job: the seller's own log says it was the input check.
    refused = [s for s in cohort if DECLINED in (root / s / "merchant.log").read_bytes().decode("utf-8", "replace")]
    check("R7 a live catalog change on a cohort seller stops its FL: it declines its input, sends nothing"
          " and the round is discarded",
          changed.status_code == 201 and state == "discarded" and declined and refused == [cohort_seller]
          and coordinator.registry.latest()["model_version"] == latest,
          "%s/%s, %s, declined in log: %s" % (changed.status_code, state, ", ".join(
              "%s:%s" % item for item in outcome.items()), ",".join(refused) or "none"))

    # R5 retries the home page, so a request that failed with 500 can still end in PASS.
    # The merchant logs, the coordinator's log and A's central log are where an unhandled exception shows up.
    crashed = {}
    logs = {seller_id: root / seller_id / "merchant.log" for seller_id in plan}
    logs["coordinator"] = root / "fl" / variant / "coordinator.log"
    logs["central"] = root / "central" / "central.log"
    for name, path in logs.items():
        text = path.read_bytes().decode("utf-8", "replace")
        if text.count("Traceback (most recent call last)"):
            crashed[name] = text.count("Traceback (most recent call last)")
    check("R8 no seller app, central app or coordinator logged an unhandled exception", not crashed,
          ", ".join("%s:%d" % item for item in sorted(crashed.items())) or "0 tracebacks")

    # Every customer, order (basket) and purchase_event ID that any seller's ledger holds, and
    # every token secret, looked for in everything the central side wrote: the coordinator's
    # registry, round ledger, auth file and request log, A's central app log, and both temp
    # folders. That is the whole demo root except the seller folders. Item IDs are public
    # catalog data and not checked.
    from commerce.packages.recommender.feature_store import FeatureStore
    secrets_ = set()
    for seller_id in plan:
        snap = FeatureStore(_paths(root, seller_id)[0], seller_id).snapshot()
        for basket in snap.baskets:
            # a purchase_event.v2 store order has no buyer (customer_id_local None)
            secrets_ |= {x for x in (basket.customer_id_local, basket.basket_id_local,
                                     basket.purchase_event_id) if x}
        secrets_.add(plan[seller_id]["token"].split(".", 1)[1])
    httpx.get(central_url + "/healthz", timeout=5.0, trust_env=False)  # a request in A's central log
    central = [path for path in root.rglob("*") if path.is_file() and path.relative_to(root).parts[0] not in plan]
    found = {path.relative_to(root).as_posix(): sum(1 for s in secrets_ if s.encode("utf-8") in path.read_bytes())
             for path in central}
    found = {path: hits for path, hits in found.items() if hits}
    areas = sorted({path.relative_to(root).parts[0] for path in central})
    check("R9 nothing of a transaction or a token is on the central side (coordinator, central app, logs, temp)",
          not found and "fl" in areas and "central" in areas,
          ", ".join("%s:%d" % item for item in sorted(found.items()))
          or "%d identifiers, %d files in %s" % (len(secrets_), len(central), "+".join(areas)))
    return checks


def merchant(args) -> int:
    """One seller: A's merchant app with the synthetic FL client turned on (child of run)."""
    import uvicorn
    from commerce.packages.fl_client.lifecycle import FLClientConfig
    from commerce.services.merchant_api.context import MerchantSettings, build_context
    from commerce.services.merchant_api.main import create_app

    features, models, attest = _paths(Path(args.root), args.seller)
    attest = None if args.install_only else attest
    if args.mode == "protected":
        fl = FLClientConfig(enabled=True, mode="protected", model_variant=args.variant,
                            coordinator_url=args.coordinator, token=os.environ["FL_DEMO_TOKEN"],
                            synthetic_attestation=attest, install_only=args.install_only, poll_seconds=1.0)
    else:
        fl = FLClientConfig(enabled=True, mode="synthetic_plaintext", model_variant=args.variant,
                            coordinator_url=args.coordinator, token=os.environ["FL_DEMO_TOKEN"],
                            synthetic_attestation=attest, install_only=args.install_only, poll_seconds=1.0)
    settings = MerchantSettings(seller_id=args.seller, feature_db_path=features, model_dir=models, fl=fl)
    factory = _runtime_factory(not args.encoder_dir, args.encoder_dir)
    app = create_app(settings, context_factory=lambda s: build_context(s, runtime_factory=factory))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command")
    child = sub.add_parser("merchant", help=argparse.SUPPRESS)
    for p in (parser, child):
        p.add_argument("--variant", default="text_relation", choices=("text_only", "text_relation", "kiosk_cart"),
                       help="kiosk_cart: model G (D0038, D0039), with --encoder-dir only")
        p.add_argument("--encoder-dir", help="frozen encoder folder for the real model (omit: CI-sized model)")
        p.add_argument("--mode", default="synthetic_plaintext", choices=MODES,
                       help="protected: pairwise-masked rounds over a five-seller cohort (D0026)")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--root", help="new or empty demo folder (default: commerce/deploy/var/fl_demo/<time>)")
    parser.add_argument("--release-dir", help="first release folder (release.json, manifest.json, weights.npz)")
    parser.add_argument("--deadline", type=int, default=300, help="round deadline in seconds")
    parser.add_argument("--keep", action="store_true", help="keep the merchants up after the rounds")
    parser.add_argument("--tamper", metavar="SELLER",
                        help="add one non-generated purchase to SELLER after attesting, to show the refusal")
    child.add_argument("--root", required=True)
    child.add_argument("--seller", required=True)
    child.add_argument("--port", type=int, required=True)
    child.add_argument("--coordinator", required=True)
    child.add_argument("--install-only", action="store_true")
    parser.add_argument("--platform-stores", type=int, default=0, metavar="N",
                        help="fill merchant-1..N with A's platform dataset (4-6); the last store stays out of the cohort")
    parser.add_argument("--rehearse", action="store_true",
                        help="fill the seller outside the cohort through A's demo seed and check the whole flow")
    parser.add_argument("--port-base", type=int, default=PORT_BASE, metavar="P",
                        help="sellers on P+1.., A's central app on P+99, the coordinator on P+100 "
                             "(default %d); another base 100 or more apart runs a second demo" % PORT_BASE)
    args = parser.parse_args(argv)
    if args.command != "merchant" and not 1024 <= args.port_base <= 65535 - 100:
        parser.error("--port-base takes 1024 to %d (it uses P+1 to P+100)" % (65535 - 100))
    if args.command != "merchant" and args.platform_stores:
        if not 4 <= args.platform_stores <= 6:  # a cohort of three or more; A's dataset has six stores
            parser.error("--platform-stores takes 4 to 6 (a cohort of three; A's dataset has six stores)")
        import importlib.util
        if importlib.util.find_spec(PLATFORM_GENERATOR) is None:
            parser.error("--platform-stores needs A's platform dataset (%s, !49)" % PLATFORM_GENERATOR)
    if args.release_dir and not args.encoder_dir:
        parser.error("--release-dir needs --encoder-dir (a real release needs the real encoder)")
    if args.variant == "kiosk_cart" and not args.encoder_dir:
        parser.error("--variant kiosk_cart needs --encoder-dir (B's CI-sized architectures have no model G)")
    return merchant(args) if args.command == "merchant" else run(args)


if __name__ == "__main__":
    raise SystemExit(main())
