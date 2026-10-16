"""Re-measure real model deltas for the D0026 clip on a trained base and a large seller.

python -m commerce.deploy.clip_probe <encoder_dir> <registry_dir | release_dir> [variant]
Base: the latest release in a registry, or a release folder (release.json, manifest.json, weights.npz).
Sellers: the g3 cohort and one large synthetic seller from the same generator (300 customers x 12 visits).
Settings: fl_demo's real-model settings and model.md §6 starting values. Clip = clip_for(steps, lr).
One train_round per seller and setting with round_id "clip-probe" and seed 0; the large seller is
scenario._seller(..., customers=300, visits=12, seed=77, with_new_item=True). Only |delta|
statistics are printed (docs/design/secure-aggregation.md §5). Nothing is sent anywhere.
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from commerce.packages.fl_client.secure_mask import FRAC_BITS, clip_for
from commerce.packages.recommender import scenario as sc
from commerce.packages.recommender.seller_runtime import SellerRuntime
from commerce.packages.recommender.serving import FrozenText
from commerce.packages.recommender.serving import load_bundle
from commerce.services.fl_coordinator.round_core import ModelRegistry

SETTINGS = {"fl_demo": dict(local_steps=20, max_local_epochs=2, n_neg=20, batch_size=16, learning_rate=1e-3),
            "model.md §6": dict(local_steps=40, max_local_epochs=6, n_neg=200, batch_size=64, learning_rate=1e-3)}
LARGE = "probe-seller-large"


def config(version, manifest, round_id, s):
    return {"schema_version": "round_config.v1", "round_id": round_id, "model_version": version,
            "manifest_hash": manifest["manifest_hash"], "architecture_version": manifest["architecture_version"],
            "min_clients": 4, "deadline": "2099-01-01T00:00:00Z", "seed": 0, **s}


def main():
    encoder, source = sys.argv[1], Path(sys.argv[2])
    VARIANT = sys.argv[3] if len(sys.argv) > 3 else "text_relation"
    if (source / "release.json").exists():
        desc, manifest, base = load_bundle(source)
    else:
        registry = ModelRegistry(source)
        desc = registry.latest()
        manifest, base = registry.manifest(desc["model_version"]), registry.tensors(desc["model_version"])
    version = desc["model_version"]
    text = FrozenText(encoder)
    data = sc.scenario()
    sellers = {s: data.sellers[s] for s in sc.COHORT}
    # scenario._seller is B's internal generator; if B renames it this probe breaks, so tell B.
    sellers[LARGE] = sc._seller(LARGE, sc.GROCERY, "식품", "large-item", customers=300, visits=12, seed=77,
                                with_new_item=True)
    out = {"base": version, "base_max_abs": float(max(np.abs(t).max() for t in base.values())),
           "events": {s: len(v.events) for s, v in sellers.items()}, "runs": []}
    runtimes = {}
    root = Path(tempfile.mkdtemp(prefix="clip-"))  # made last, so the finally below always removes it
    try:
        for s, seller in sellers.items():
            rt = SellerRuntime(s, root / s / "features.sqlite", root / s / "models", text=text)
            sc.load_seller(rt, seller)
            rt.install_release(desc, manifest, base, model_variant=VARIANT)
            runtimes[s] = rt
        for name, s in SETTINGS.items():
            clip = clip_for(s["local_steps"], s["learning_rate"])
            for seller, rt in runtimes.items():
                started = time.perf_counter()
                res = rt.train_round(rt.get_local_data_ref(), config(version, manifest, "clip-probe", s),
                                     model_variant=VARIANT)
                flat = np.abs(np.concatenate([res.shared_delta[k].ravel() for k in sorted(res.shared_delta)]))
                out["runs"].append({
                    "variant": VARIANT, "settings": name, "clip": clip, "seller": seller, "completed": res.completed,
                    "seconds": round(time.perf_counter() - started, 1), "elements": int(flat.size),
                    "max_abs": float(flat.max()), "p99_9_abs": float(np.quantile(flat, 0.999)),
                    "clipped_elements": int((flat > clip).sum()), "max_over_clip": float(flat.max() / clip),
                    "quant_step": 2.0 ** -FRAC_BITS})
                print(json.dumps(out["runs"][-1], ensure_ascii=False), flush=True)
    finally:  # the synthetic seller DBs and models never outlive the probe
        for rt in runtimes.values():
            rt.close()
        shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
