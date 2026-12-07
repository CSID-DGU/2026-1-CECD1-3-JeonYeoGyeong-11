"""The first service release from a lab FL run (model-lab.md §6).

    python -m commerce.evaluation.release_bundle --run commerce/evaluation/runs/fl_100/<run folder> \\
        --encoder-dir commerce/evaluation/cache/encoders/<model>/<revision> \\
        --model-version ic100-R_lm-r500 --out commerce/evaluation/outputs/releases/ic100-R_lm-r500

Reads the run's shared_weights.pt and record.json, loads the chosen round (the
final round by default, evaluation.md §5) into the registered service
architecture of the run's variant, and writes release.json, manifest.json,
weights.npz and provenance.json. The run's text artifact and preprocessing must
equal this checkout's, so the release scores the text the seller encodes.

C imports the folder (release.json, manifest.json, weights.npz) into its registry
and hands it to each seller's install_release; provenance.json stays with the lab
records. The weights come from an unprotected FL simulation over Instacart
virtual sellers (D0020); the held-out A-0 sellers took no part.

A kiosk_lab run (kiosk_weights.pt, D0038) becomes a v3 kiosk_cart folder the same
way (bundle_kiosk); its provenance names the run's data, which is synthetic or
Dunnhumby in this repository, so such a folder is for a local install only.
"""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

import torch

from commerce.packages.recommender.kiosk_g import KIOSK_VARIANT
from commerce.packages.recommender.serving import (
    SERVICE_ARCHITECTURES, SERVICE_ENCODER, VARIANT_OF_ARCHITECTURE, architecture_for, build_manifest, build_model,
    canonical_npz, preprocessing_for, shared_tensors, write_bundle,
)
from commerce.packages.recommender.text_encoder import artifact_hash
from commerce.packages.recommender.z_cache import preprocessing_version

VARIANT_OF_LAB = {"T_lm": "text_only", "R_lm": "text_relation"}
# AGENTS.md C: only Instacart-trained bases go into Git. A kiosk_lab run cannot train on Instacart
# (relative time has no calendar day), so a kiosk_cart folder is never written under here.
GIT_RELEASES = Path(__file__).resolve().parents[1] / "models" / "releases"
KIOSK_USE = ("local install only: AGENTS.md C admits only Instacart-trained bases into Git, "
             "and the v3 service base's public data is still open (D0038, D0039)")


def bundle_kiosk(run: Path, out: Path, model_version: str, text_artifact_hash: str, *,
                 architectures=SERVICE_ARCHITECTURES, variants=VARIANT_OF_ARCHITECTURE) -> dict:
    """A v3 (kiosk_cart, D0038) release folder from a kiosk_lab run's kiosk_weights.pt: the final
    round's shared state, scaler buffers included. Only the arm G with the service encoder
    (MiniLM, not the hash stand-in) can become one. Where the folder may live (local install only, or
    Git) is a human decision: AGENTS.md C admits only Instacart-trained bases into Git."""
    resolved = Path(out).resolve()
    if resolved == GIT_RELEASES or GIT_RELEASES in resolved.parents:
        raise SystemExit("a kiosk_cart folder is for a local install only, not %s (AGENTS.md C)" % GIT_RELEASES)
    record = json.loads((run / "record.json").read_text(encoding="utf-8"))
    saved = torch.load(run / "kiosk_weights.pt", map_location="cpu", weights_only=True)
    arch = architecture_for(KIOSK_VARIANT, architectures, variants)
    if saved["architecture"] != arch.config.architecture_version or not saved["config"]["storeco"]:
        raise SystemExit("the run is %s, the service registers %s" % (saved["architecture"],
                                                                      arch.config.architecture_version))
    if saved["config"] != asdict(arch.config):
        # settings that keep the tensor shapes (n_heads, co_eps, co_half_life, max_cart...) still change G
        differ = sorted(k for k in set(saved["config"]) | set(asdict(arch.config))
                        if saved["config"].get(k) != asdict(arch.config).get(k))
        raise SystemExit("the run's G settings differ from the service's: %s" % ", ".join(differ))
    encoder = record.get("encoder")
    if encoder is None or "hash stand-in name vectors" in record.get("labels", []):
        raise SystemExit("the run did not encode names with the service encoder")
    if encoder["text_artifact_hash"] != text_artifact_hash:
        raise SystemExit("the run encoded text with another artifact than --encoder-dir")
    if encoder["preprocessing_version"] != preprocessing_version():
        raise SystemExit("the run's text builder differs from this checkout")
    model = build_model(arch.config)
    model.load_state_dict(saved["final_round_shared"], strict=True)
    tensors = shared_tensors(model)
    manifest = build_manifest(arch, text_artifact_hash, preprocessing_for(arch.config))
    data = canonical_npz(tensors, [t["name"] for t in manifest["tensors"]])
    release = {"schema_version": "model_release.v1", "model_version": model_version,
               "manifest_hash": manifest["manifest_hash"], "weights_sha256": hashlib.sha256(data).hexdigest(),
               "weights_size_bytes": len(data)}
    write_bundle(out, release, manifest, data)
    provenance = {
        "kind": "unprotected FL simulation (D0020), not a protected FL release", "use": KIOSK_USE,
        "data": record.get("data"), "run": run.name, "service_variant": arch.variant,
        "architecture_version": arch.version, "architecture": saved["architecture"], "round": "final",
        "rounds": record.get("training", {}).get("rounds"), "seed": record.get("settings", {}).get("seed"),
        "labels": record.get("labels"),
    }
    (out / "provenance.json").write_text(json.dumps(provenance, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"release": release, "provenance": provenance}


def bundle(run: Path, out: Path, model_version: str, text_artifact_hash: str, *, which: str = "final",
           architectures=SERVICE_ARCHITECTURES, variants=VARIANT_OF_ARCHITECTURE) -> dict:
    if (run / "kiosk_weights.pt").is_file():
        if which != "final":
            raise SystemExit("a kiosk_lab run keeps only its final round")
        return bundle_kiosk(run, out, model_version, text_artifact_hash, architectures=architectures,
                            variants=variants)
    record = json.loads((run / "record.json").read_text(encoding="utf-8"))
    saved = torch.load(run / "shared_weights.pt", map_location="cpu", weights_only=True)
    lab_variant = saved["variant"]
    if lab_variant not in VARIANT_OF_LAB:
        raise SystemExit("only the lm variants are service models, not %s" % lab_variant)
    arch = architecture_for(VARIANT_OF_LAB[lab_variant], architectures, variants)
    if saved["architecture"] != arch.config.architecture_version:
        raise SystemExit("the run used %s, the service registers %s" % (saved["architecture"],
                                                                         arch.config.architecture_version))
    preprocessing = preprocessing_version()
    if record["encoder"]["text_artifact_hash"] != text_artifact_hash:
        raise SystemExit("the run encoded text with another artifact than --encoder-dir")
    if record["encoder"]["preprocessing_version"] != preprocessing:
        raise SystemExit("the run's text builder or relation definition differs from this checkout")
    model = build_model(arch.config)
    model.load_state_dict(saved["%s_round_shared" % which], strict=True)
    tensors = shared_tensors(model)
    manifest = build_manifest(arch, text_artifact_hash, preprocessing)
    data = canonical_npz(tensors, [t["name"] for t in manifest["tensors"]])
    release = {"schema_version": "model_release.v1", "model_version": model_version,
               "manifest_hash": manifest["manifest_hash"], "weights_sha256": hashlib.sha256(data).hexdigest(),
               "weights_size_bytes": len(data)}
    write_bundle(out, release, manifest, data)
    settings = record["settings"]
    provenance = {
        "kind": "unprotected FL simulation (D0020), not a protected FL release",
        "data": "Instacart virtual sellers, %d sellers, target %s" % (settings["sellers"], settings["target"]),
        "run": run.name, "variant": lab_variant, "service_variant": arch.variant,
        "architecture_version": arch.version, "round": which,
        "round_number": settings["rounds"] if which == "final" else saved["best_round"],
        "rounds": settings["rounds"], "seed": settings["seed"], "code": record.get("code"),
        "labels": record.get("labels"),
    }
    if record.get("resumed"):
        # fl_lab --init-from: the first start_round rounds are another run's (its folder name only).
        resumed = record["resumed"]
        provenance["continued_from"] = {"run": Path(resumed["from"]).parent.name,
                                        "start_round": resumed["start_round"]}
    (out / "provenance.json").write_text(json.dumps(provenance, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"release": release, "provenance": provenance}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--encoder-dir", type=Path, required=True)
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--round", choices=("final", "best"), default="final")
    args = parser.parse_args(argv)
    if args.out.exists():
        raise SystemExit("%s exists; a release is never rewritten" % args.out)
    result = bundle(args.run, args.out, args.model_version, artifact_hash(args.encoder_dir, SERVICE_ENCODER),
                    which=args.round)
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
