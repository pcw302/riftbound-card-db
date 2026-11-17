"""Accuracy benchmarks and model training. Their heavy imports (PyTorch, Ultralytics)
happen inside each command, so other commands start quickly."""

import argparse
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from riftbound_card_db.cli.common import make_detector, make_reader
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.detect import CardDetector, ClassicDetector
from riftbound_card_db.vision.embed import Embedder
from riftbound_card_db.vision.index import HEAD_PATH, load_index

if TYPE_CHECKING:  # for the annotation only; the module is imported inside the commands
    from riftbound_card_db.admin.scan_data import ScanSplit


def cmd_evaluate(args: argparse.Namespace, paths: DataPaths) -> None:
    from riftbound_card_db.vision.ai_detect import AIDetector  # slow imports, see the note at the top
    from riftbound_card_db.vision.evaluate import (
        format_report,
        format_scene_report,
        run_benchmark,
        run_scene_benchmark,
        save_results,
    )

    catalog_db = paths.catalog_db
    index = load_index(catalog_db, paths.index)
    embedder = Embedder()
    print(f"Simulating {args.samples} single-card photos (seed {args.seed}) and identifying them...")
    single = run_benchmark(catalog_db, paths.images, index, embedder, args.samples, args.seed)
    print(format_report(single))
    detectors: list[CardDetector] = [ClassicDetector(), AIDetector()]
    scenes = []
    for detector in detectors:
        print(f"\nSimulating {args.photos} photos of several cards (seed {args.seed}), {detector.name} detector...")
        result = run_scene_benchmark(paths.images, index, embedder, detector, args.photos, args.seed)
        scenes.append(result)
    print(format_scene_report(scenes))
    saved_to = save_results(single, scenes, paths.benchmarks)
    print(f"\nSaved to {saved_to}")


def print_split_notes(split: "ScanSplit") -> None:
    """What scan_split left out, so a smaller count than expected is never a mystery."""
    if split.skipped:
        print(f"skipped {split.skipped} scan card(s): photo missing")
    if split.excluded:
        print(f"left out {split.excluded} scan card(s): scans of labelled real photos (data/real_photos/ is the test set)")


def cmd_evaluate_real(args: argparse.Namespace, paths: DataPaths) -> None:
    from dataclasses import asdict
    from datetime import datetime, timezone

    from riftbound_card_db.admin.scan_data import run_scan_benchmark, scan_split
    from riftbound_card_db.collection import db
    from riftbound_card_db.errors import PipelineError
    from riftbound_card_db.files import JsonObject
    from riftbound_card_db.vision.evaluate_real import (
        format_real_report,
        models_used,
        run_real_benchmark,
        save_real_results,
    )

    train_first = "Train one first from the admin page or with `train-identifier`/`train-detector`."
    # An explicit --head / --detector-weights must exist (checked before the slow model loading).
    # The default head may be absent: that means plain CLIP, as everywhere else.
    if args.head is not None and not args.head.is_file():
        raise PipelineError(f"The identification layer {args.head} does not exist.", train_first)
    if args.detector_weights is not None and not args.detector_weights.is_file():
        raise PipelineError(f"The detector weights {args.detector_weights} do not exist.", train_first)
    if args.detector_weights is not None and args.detector != "ai":
        raise PipelineError(
            "Detector weights only apply to the AI detector, but --detector classic was given.",
            "Drop --detector-weights, or use --detector ai.",
        )
    head_path = args.head or HEAD_PATH
    detector: CardDetector
    weights: Path | None = None
    if args.detector == "ai":
        from riftbound_card_db.vision.ai_detect import AIDetector  # slow imports, see the note at the top
        from riftbound_card_db.vision.train_detector import DETECTOR_PATH

        weights = args.detector_weights or DETECTOR_PATH
        detector = AIDetector(weights)
    else:
        detector = ClassicDetector()
    models = models_used(head_path, weights)

    catalog_db = paths.catalog_db
    index = load_index(catalog_db, paths.index, head_path)
    print("Identifying the cards in every labelled real photo...")
    embedder = Embedder()
    results = run_real_benchmark(paths.real_photos, index, embedder, catalog_db, detector, make_reader(args, catalog_db))
    print(format_real_report(results))
    # Confirmed scans of real users, held out by scan (admin/scan_data.py): the picture-only score on them.
    con = db.connect(paths.collection_db)
    try:
        split = scan_split(con, paths.scans, paths.real_photos)
    finally:
        con.close()
    scans: JsonObject | None = None
    if split.validation:
        benchmark = run_scan_benchmark(split.validation, index, embedder, split.skipped)
        scans = asdict(benchmark)
        print(f"\nHeld-out scans: right {benchmark.right}/{benchmark.cards} (picture only)")
    print_split_notes(split)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    saved_to = save_real_results(results, scans, models, args.out or paths.benchmarks_real / f"{stamp}.json")
    print(f"\nSaved to {saved_to}")


def cmd_train_identifier(args: argparse.Namespace, paths: DataPaths) -> None:
    from riftbound_card_db.admin.scan_data import ScanCrop, scan_split
    from riftbound_card_db.collection import db
    from riftbound_card_db.errors import PipelineError
    from riftbound_card_db.vision.train_identifier import (  # slow import (PyTorch), see the note at the top
        HEAD_PATH,
        format_training_report,
        install_head,
        train_identifier,
    )

    scan_crops: list[ScanCrop] | None = None
    if args.with_scans:
        # Only the train half: the held-out half is what evaluate-real scores (admin/scan_data.py).
        con = db.connect(paths.collection_db)
        try:
            split = scan_split(con, paths.scans, paths.real_photos)
        finally:
            con.close()
        print_split_notes(split)
        scan_crops = split.train
        if not scan_crops:
            raise PipelineError(
                "No confirmed scans to train on.",
                "Scan and confirm some cards in the app first, or train without --with-scans.",
            )
        print(f"Using {len(scan_crops)} confirmed scan crop(s) from the training half of your scans.")
    catalog_db = paths.catalog_db
    index = load_index(catalog_db, paths.index)
    run_dir = paths.identifier_runs / f"seed{args.seed}"
    new_head, report = train_identifier(
        index, paths.images, Embedder(), run_dir, args.photos_per_card, args.epochs, args.seed, scan_crops
    )
    print(format_training_report(report))
    if args.install:
        print(f"Installed the new identification layer as {install_head(new_head)}")
    else:
        print(f"Trained layer saved to {new_head} (the layer in use was NOT changed).")
        print(f"To use it: cp {new_head} {HEAD_PATH}  (or train with --install)")


def cmd_train_detector(args: argparse.Namespace, paths: DataPaths) -> None:
    from riftbound_card_db.vision.train_detector import (  # slow import, see the note at the top
        DETECTOR_PATH,
        install_detector,
        train,
        write_dataset,
    )

    dataset_dir = paths.detector_dataset
    shutil.rmtree(dataset_dir, ignore_errors=True)  # always start fresh: same seed, same photos
    print(f"Rendering {args.photos} training + {args.val_photos} validation photos (seed {args.seed})...")
    data_yaml = write_dataset(paths.images, dataset_dir, args.photos, args.val_photos, args.seed)
    print(f"Training for {args.epochs} epochs on CPU (this takes a while)...")
    new_weights = train(data_yaml, paths.detector_runs, args.epochs, args.seed)
    if args.install:
        print(f"Installed the new detector as {install_detector(new_weights)}")
    else:
        print(f"Trained detector saved to {new_weights} (the detector in use was NOT changed).")
        print(f"To use it: cp {new_weights} {DETECTOR_PATH}  (or train with --install)")


def cmd_figures(args: argparse.Namespace, paths: DataPaths) -> None:
    """Redraw the admin page's figures from the saved results (nothing is measured)."""
    from riftbound_card_db.admin.figures import make_figures  # matplotlib is slow to import
    from riftbound_card_db.collection import db

    con = db.connect(paths.collection_db)
    try:
        results = make_figures(paths, con)
    finally:
        con.close()
    for name, reason in results.items():
        print(f"{name}: written" if reason is None else f"{name}: skipped: {reason}")
