"""SEM + Cellpose-SAM v2: Kacheln vorbereiten, fine-tunen und Lernkurve speichern.

Aufruf:
    python sem_training.py prepare --image ".../C2_001.tif" --mask ".../C2_001_masks.tif"
    python sem_training.py train

Standard-Arbeitsordner: C:\\SEM_Training (mit --base änderbar).
"""
import argparse
import csv
from pathlib import Path

import numpy as np
import tifffile


def tile_positions(length: int, tile: int):
    if length <= tile:
        return [0]
    result = list(range(0, length - tile + 1, tile))
    if result[-1] != length - tile:
        result.append(length - tile)  # letzten Rand abdecken
    return result


def prepare(args):
    image = tifffile.imread(args.image)
    mask = tifffile.imread(args.mask)
    if image.ndim == 3 and image.shape[-1] in (3, 4):
        pass  # RGB/RGBA
    elif image.ndim != 2:
        raise ValueError(f"Bild erwartet 2D oder RGB, erhalten: {image.shape}")
    if mask.ndim != 2 or not np.issubdtype(mask.dtype, np.integer):
        raise ValueError("Maske muss ein zweidimensionales Integer-Array sein")
    if image.shape[:2] != mask.shape:
        raise ValueError(f"Bild {image.shape[:2]} und Maske {mask.shape} passen nicht")
    if np.min(mask) < 0:
        raise ValueError("Negative IDs in der Maske")
    if mask.max() == 0:
        raise ValueError("Maske enthält keine Partikel")

    train_dir = args.base / "train"
    train_dir.mkdir(parents=True, exist_ok=True)
    if list(train_dir.glob("*_masks.tif")) and not args.overwrite:
        raise RuntimeError(f"Trainingsordner enthält bereits Masken: {train_dir}. "
                           "Bitte leeren oder --overwrite verwenden.")

    h, w = mask.shape
    tile = args.tile
    if min(h, w) < tile:
        raise ValueError(f"Bild {w}x{h} kleiner als Kachel {tile}; --tile verkleinern")
    n = 0
    rows = []
    for y in tile_positions(h, tile):
        for x in tile_positions(w, tile):
            img_tile = image[y:y+tile, x:x+tile]
            mask_tile = mask[y:y+tile, x:x+tile]
            ids = np.unique(mask_tile)
            ids = ids[ids != 0]
            if len(ids) < args.min_particles:
                continue
            if len(ids) > 65535:
                raise ValueError("Mehr als 65535 Partikel in einer Kachel")
            # Einmalig umnummerieren: jeder Original-ID entspricht genau ein Label.
            relabel = np.zeros(mask_tile.shape, dtype=np.uint16)
            for i, old in enumerate(ids, 1):
                relabel[mask_tile == old] = i
            stem = f"{args.image.stem}_tile_{n:04d}"
            tifffile.imwrite(train_dir / f"{stem}.tif", img_tile)
            tifffile.imwrite(train_dir / f"{stem}_masks.tif", relabel)
            rows.append((stem, x, y, len(ids)))
            n += 1
    if n == 0:
        raise RuntimeError("Keine Kacheln erzeugt. --min-particles reduzieren.")
    with (args.base / "tiles.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["tile", "x_px", "y_px", "number_of_partial_or_full_objects"])
        writer.writerows(rows)
    print(f"Fertig: {n} Bild-/Maskenpaare in {train_dir}")
    print(f"Original: {w}x{h} px, {len(np.unique(mask))-1} unterschiedliche Masken-IDs")
    print("WICHTIG: Kacheln können abgeschnittene Partikel enthalten; vor Training ansehen.")
    print("Train-/Validierungsdaten müssen aus unterschiedlichen Originalbildern stammen.")


def train_model(args):
    import torch
    import matplotlib.pyplot as plt
    from cellpose import io, models, train
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA nicht verfügbar. NVIDIA-Treiber/PyTorch-CUDA prüfen.")
    print("GPU:", torch.cuda.get_device_name(0))
    print("Cellpose-Version:", __import__("cellpose").__version__ if hasattr(__import__("cellpose"), "__version__") else "unbekannt")
    train_dir = args.base / "train"
    if not train_dir.exists() or not list(train_dir.glob("*_masks.tif")):
        raise RuntimeError(f"Keine Trainingsmasken in {train_dir}. Zuerst 'prepare' ausführen.")

    val_dir = args.base / "validation"
    has_validation = val_dir.exists() and bool(list(val_dir.glob("*_masks.tif")))
    if not has_validation:
        print("ACHTUNG: Keine unabhängigen Validierungsdaten. Nur Training Loss verfügbar.")
    # Die offizielle Cellpose-API lädt passende *_masks.tif zur Bilddatei.
    data = io.load_train_test_data(
        str(train_dir), str(val_dir) if has_validation else None,
        image_filter=None, mask_filter="_masks", look_one_level_down=False
    )
    images, labels, image_names, val_images, val_labels, val_names = data
    print(f"Train: {len(images)} Kacheln; Validation: {len(val_images) if val_images is not None else 0}")
    if len(images) == 0:
        raise RuntimeError("Cellpose hat keine Bild-/Maskenpaare gefunden")

    model = models.CellposeModel(gpu=True, pretrained_model="cpsam_v2")
    model_path, train_losses, val_losses = train.train_seg(
        model.net,
        train_data=images,
        train_labels=labels,
        test_data=val_images if has_validation else None,
        test_labels=val_labels if has_validation else None,
        batch_size=1,
        learning_rate=1e-5,
        weight_decay=0.1,
        n_epochs=args.epochs,
        min_train_masks=args.min_particles,
        save_path=str(train_dir),
        save_every=args.save_every,
        model_name=args.model_name,
    )
    results = args.base / "results"
    results.mkdir(parents=True, exist_ok=True)
    t = np.asarray(train_losses, dtype=float)
    v = np.asarray(val_losses, dtype=float) if val_losses is not None else np.array([])
    with (results / "loss.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["epoch_index", "train_loss", "validation_loss"])
        for i, loss in enumerate(t):
            writer.writerow([i, loss, v[i] if has_validation and i < len(v) else ""])
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.plot(np.arange(len(t)), t, label="Training Loss")
    if has_validation and len(v) == len(t):
        ax.plot(np.arange(len(v)), v, label="Validation Loss")
    ax.set(xlabel="Epoche (Index)", ylabel="Loss", title="Cellpose-SAM Fine-Tuning")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(results / "loss.png", dpi=200)
    plt.close(fig)
    print("Modell:", model_path)
    print("Lernkurve:", results / "loss.png")
    print("Loss-Tabelle:", results / "loss.csv")


def main():
    parser = argparse.ArgumentParser(description="SEM-Trainingspipeline für Cellpose 4")
    parser.add_argument("--base", type=Path, default=Path(r"C:\SEM_Training"))
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare", help="Originalbild + Annotation kacheln")
    p.add_argument("--image", type=Path, required=True)
    p.add_argument("--mask", type=Path, required=True)
    p.add_argument("--tile", type=int, default=512)
    p.add_argument("--min-particles", type=int, default=5)
    p.add_argument("--overwrite", action="store_true")
    t = sub.add_parser("train", help="Cellpose-SAM v2 Fine-Tuning + Loss-Plot")
    t.add_argument("--epochs", type=int, default=100)
    t.add_argument("--min-particles", type=int, default=5)
    t.add_argument("--save-every", type=int, default=25)
    t.add_argument("--model-name", type=str, default="C2_first")
    args = parser.parse_args()
    args.base.mkdir(parents=True, exist_ok=True)
    if args.action == "prepare":
        prepare(args)
    else:
        train_model(args)


if __name__ == "__main__":
    main()
